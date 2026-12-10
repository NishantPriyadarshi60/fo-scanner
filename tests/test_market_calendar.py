from datetime import date, datetime

from fo_scanner.market_calendar import (
    IST,
    expiry_chain_tradable,
    holiday_name,
    in_expiry_settlement_window,
    is_nse_fo_holiday,
    market_session_open,
    select_recordable_expiries,
    spot_may_be_stale,
)


def test_market_open_weekday_lunch():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=IST)  # Tuesday
    assert market_session_open(now) is True


def test_market_closed_after_1545():
    now = datetime(2026, 12, 9, 16, 0, tzinfo=IST)
    assert market_session_open(now) is False


def test_expiry_cutoff_after_1530():
    exp = date(2026, 12, 9)
    before = datetime(2026, 12, 9, 15, 29, tzinfo=IST)
    after = datetime(2026, 12, 9, 15, 31, tzinfo=IST)
    assert expiry_chain_tradable(exp, before) is True
    assert expiry_chain_tradable(exp, after) is False


def test_settlement_window():
    exp = date(2026, 12, 9)
    mid = datetime(2026, 12, 9, 15, 15, tzinfo=IST)
    assert in_expiry_settlement_window(exp, mid) is True


def test_spot_stale_after_cash_close():
    assert spot_may_be_stale(datetime(2026, 12, 9, 15, 30, tzinfo=IST)) is False
    assert spot_may_be_stale(datetime(2026, 12, 9, 15, 31, tzinfo=IST)) is True
    assert spot_may_be_stale(datetime(2026, 12, 9, 15, 45, tzinfo=IST)) is True
    assert spot_may_be_stale(datetime(2026, 12, 9, 15, 46, tzinfo=IST)) is False


def test_christmas_2026_is_holiday_and_closes_session():
    assert is_nse_fo_holiday(date(2026, 12, 25)) is True
    assert holiday_name(date(2026, 12, 25)) == "Christmas"
    noon = datetime(2026, 12, 25, 12, 0, tzinfo=IST)
    assert market_session_open(noon) is False


def test_ordinary_friday_not_holiday():
    assert is_nse_fo_holiday(date(2026, 12, 11)) is False


def test_unknown_year_holiday_fails_closed():
    assert is_nse_fo_holiday(date(2027, 1, 26)) is True
    noon = datetime(2027, 1, 4, 12, 0, tzinfo=IST)  # Monday
    assert market_session_open(noon) is False


def test_select_recordable_expiries_skips_expired_before_limit():
    listed = [
        date(2026, 12, 8),
        date(2026, 12, 15),
        date(2026, 12, 22),
        date(2026, 12, 29),
    ]
    after_cutoff = datetime(2026, 12, 15, 15, 31, tzinfo=IST)
    assert select_recordable_expiries(listed, limit=2, now=after_cutoff) == [
        date(2026, 12, 22),
        date(2026, 12, 29),
    ]
    before_cutoff = datetime(2026, 12, 15, 15, 29, tzinfo=IST)
    assert select_recordable_expiries(listed, limit=2, now=before_cutoff) == [
        date(2026, 12, 15),
        date(2026, 12, 22),
    ]


def test_past_expiry_not_tradable():
    now = datetime(2026, 12, 16, 10, 0, tzinfo=IST)
    assert expiry_chain_tradable(date(2026, 12, 15), now) is False


def test_spot_stale_uses_observation_utc():
    from datetime import timezone

    # 15:31 IST == 10:01 UTC
    obs = datetime(2026, 12, 9, 10, 1, tzinfo=timezone.utc)
    assert spot_may_be_stale(obs) is True
    midday = datetime(2026, 12, 9, 6, 30, tzinfo=timezone.utc)  # 12:00 IST
    assert spot_may_be_stale(midday) is False


def test_holiday_calendar_known_years():
    from fo_scanner.market_calendar import holiday_calendar_known

    assert holiday_calendar_known(2026) is True
    assert holiday_calendar_known(2027) is False
