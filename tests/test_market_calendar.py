from datetime import date, datetime

from fo_scanner.market_calendar import (
    IST,
    expiry_chain_tradable,
    holiday_name,
    in_expiry_settlement_window,
    is_nse_fo_holiday,
    market_session_open,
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
    from fo_scanner.market_calendar import spot_may_be_stale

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
