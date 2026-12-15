from datetime import datetime, timedelta

import pytest

from fo_scanner.analytics.straddle import (
    QuoteLeg,
    StraddleInput,
    compute_straddle_point,
    quote_price,
    straddle_series,
)
from fo_scanner.market_calendar import IST

T0 = datetime(2026, 12, 11, 10, 0, tzinfo=IST)


def legs(k, ce=(100.0, 102.0, 101.5, 12.0), pe=(90.0, 92.0, 91.0, 13.0)):
    return (QuoteLeg(k, "CE", *ce), QuoteLeg(k, "PE", *pe))


def inp(legs_, atm=25900.0, f=25910.0, spot=25890.0, t=T0):
    return StraddleInput(t, atm, f, spot, tuple(legs_))


def test_mid_preferred_and_band():
    p = compute_straddle_point(inp(legs(25900)))
    assert p.ce_price == 101.0 and p.ce_source == "mid"
    assert p.pe_price == 91.0 and p.pe_source == "mid"
    assert p.straddle == 192.0
    assert p.straddle_iv == pytest.approx(12.5) and p.iv_legs == 2
    assert p.anchor == 25910.0 and p.anchor_source == "synthetic_f"
    assert p.band_lower == 25718.0 and p.band_upper == 26102.0
    assert p.band_pct == pytest.approx(192.0 / 25910.0 * 100)
    assert p.atm_source == "recorded_atm"


@pytest.mark.parametrize(
    "bid,ask,last,expected",
    [
        (10.0, 9.0, 9.6, (9.6, "ltp")),     # crossed → LTP
        (0.0, 9.0, 9.6, (9.6, "ltp")),      # zero bid → LTP
        (None, 9.0, 9.6, (9.6, "ltp")),     # missing bid → LTP
        (9.0, 9.0, 9.6, (9.0, "mid")),      # locked market is valid
        (10.0, 9.0, None, (None, "none")),  # crossed, no LTP
        (None, None, 0.0, (None, "none")),
    ],
)
def test_quote_price_fallbacks(bid, ask, last, expected):
    assert quote_price(bid, ask, last) == expected


def test_crossed_quote_uses_ltp_and_records_source():
    p = compute_straddle_point(inp(legs(25900, ce=(105.0, 100.0, 102.0, 12.0))))
    assert p.ce_source == "ltp" and p.ce_price == 102.0
    assert p.straddle == 102.0 + 91.0


def test_missing_and_zero_iv():
    p = compute_straddle_point(inp(legs(25900, ce=(100.0, 102.0, 101.0, None), pe=(90.0, 92.0, 91.0, 0.0))))
    assert p.straddle_iv is None and p.iv_legs == 0
    assert p.straddle == 192.0  # price path unaffected
    q = compute_straddle_point(inp(legs(25900, ce=(100.0, 102.0, 101.0, float("nan")), pe=(90.0, 92.0, 91.0, 14.0))))
    assert q.straddle_iv == 14.0 and q.iv_legs == 1


def test_atm_fallbacks():
    chain = [*legs(25850), *legs(25900), *legs(25950)]
    # recorded ATM not listed → nearest synthetic F
    p = compute_straddle_point(inp(chain, atm=26500.0, f=25940.0))
    assert p.atm_strike == 25950 and p.atm_source == "nearest_synthetic_f"
    # no F → nearest spot, anchor falls back to spot
    p = compute_straddle_point(inp(chain, atm=None, f=None, spot=25860.0))
    assert p.atm_strike == 25850 and p.atm_source == "nearest_spot"
    assert p.anchor == 25860.0 and p.anchor_source == "underlying_ltp"
    # recorded ATM with only one side → falls back
    one_side = [QuoteLeg(25900, "CE", 1, 2, 1.5, 10), *legs(25950)]
    p = compute_straddle_point(inp(one_side, atm=25900.0, f=25905.0))
    assert p.atm_strike == 25950


def test_no_legs_or_no_anchor():
    p = compute_straddle_point(inp([], atm=None, f=None, spot=None))
    assert p.atm_strike is None and p.straddle is None and p.band_lower is None
    p = compute_straddle_point(inp(legs(25900), atm=25900.0, f=None, spot=None))
    assert p.straddle == 192.0 and p.anchor is None and p.band_upper is None


def test_one_leg_unpriced_gives_no_straddle():
    p = compute_straddle_point(inp(legs(25900, pe=(None, None, None, 12.0))))
    assert p.pe_source == "none" and p.straddle is None and p.band_pct is None


def test_series_summary():
    items = [
        inp(legs(25900), t=T0),
        inp(legs(25900, ce=(110.0, 112.0, 111.0, 13.0)), t=T0 + timedelta(minutes=5)),
    ]
    out = straddle_series(items)
    s = out["summary"]
    assert s["points"] == 2 and s["valid_points"] == 2
    assert s["straddle_change"] == pytest.approx(10.0)
    assert s["straddle_iv_change"] == pytest.approx(0.5)
    assert s["latest"]["straddle"] == 202.0
    assert out["series"][1]["received_at"].endswith("+05:30")
    empty = straddle_series([])
    assert empty["summary"]["latest"] is None and empty["series"] == []
