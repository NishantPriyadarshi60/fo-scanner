from datetime import datetime, timedelta

from fo_scanner.analytics.oi_drift import MaxPainPoint, summarize_max_pain_drift
from fo_scanner.market_calendar import IST

T0 = datetime(2026, 12, 11, 10, 0, tzinfo=IST)


def pts(values, tied=()):
    return [
        MaxPainPoint(T0 + timedelta(minutes=i), v, i in tied, 25900.0 + i, 25920.0 + i)
        for i, v in enumerate(values)
    ]


def test_drift_summary():
    out = summarize_max_pain_drift(pts([25900, 25900, 25950, 26000, 25950]))
    s = out["summary"]
    assert s["start"] == 25900 and s["current"] == 25950
    assert s["drift"] == 50 and s["direction"] == "up"
    assert s["min"] == 25900 and s["max"] == 26000
    assert s["shift_count"] == 3
    assert len(out["series"]) == 5
    assert out["series"][0]["received_at"].endswith("+05:30")
    assert out["series"][0]["synthetic_f"] == 25920.0


def test_ties_and_missing_are_nulls_and_counted():
    out = summarize_max_pain_drift(pts([None, 25900, None, 25850], tied={0}))
    s = out["summary"]
    assert s["tied_points"] == 1 and s["missing_points"] == 1
    assert s["start"] == 25900 and s["current"] == 25850 and s["direction"] == "down"
    assert s["shift_count"] == 1
    assert out["series"][0]["max_pain_strike"] is None and out["series"][0]["tied"] is True


def test_all_missing_or_empty():
    for data in ([], pts([None, None], tied={1})):
        s = summarize_max_pain_drift(data)["summary"]
        assert s["current"] is None and s["drift"] is None and s["direction"] == "n/a"
        assert s["shift_count"] == 0


def test_flat():
    s = summarize_max_pain_drift(pts([26000, 26000]))["summary"]
    assert s["drift"] == 0 and s["direction"] == "flat" and s["shift_count"] == 0
