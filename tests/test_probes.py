import csv
from datetime import date, datetime, timedelta

from fo_scanner.market_calendar import IST
from fo_scanner.probes.common import stickiness
from fo_scanner.probes.futures_1m import (
    alignment_check,
    analyze_futures_bars,
    demo_futures_bars,
    resolve_futures_security_id,
)
from fo_scanner.probes.rolling_option import analyze_rolling, span_summary
from fo_scanner.providers.dhan_history import MinuteBar, RollingOptionBar

T0 = datetime(2026, 12, 7, 9, 15, tzinfo=IST)


def bar(i, oi=100.0, close=26000.0):
    return MinuteBar(T0 + timedelta(minutes=i), close, close, close, close, 10.0, oi)


def test_stickiness():
    s = stickiness([1, 1, 1, 2, 2, None, 3])
    assert s["pairs"] == 4 and s["zero_change_pct"] == 75.0
    assert stickiness([None])["zero_change_pct"] is None


def test_futures_report_counts_gaps_dupes_and_oi():
    bars = [bar(i) for i in range(375) if i not in (10, 20)] + [bar(5)]
    r = analyze_futures_bars(bars)
    assert r["duplicates"] == 1 and r["days"][0]["missing_minutes"] == 2
    assert r["days"][0]["first_missing"] == ["09:25", "09:35"]
    assert r["oi_verdict"] == "OI populated" and r["oi_stickiness_all"]["zero_change_pct"] == 100.0


def test_futures_oi_absent_or_zero():
    assert analyze_futures_bars([bar(i, oi=None) for i in range(5)])["oi_verdict"].startswith("OI missing")
    assert analyze_futures_bars([bar(i, oi=0.0) for i in range(5)])["oi_verdict"] == "OI field present but all zero"
    assert analyze_futures_bars([])["oi_verdict"] == "no bars returned"


def test_alignment_same_minute_vs_previous():
    bars = [bar(i, close=26000.0 + i) for i in range(30)]
    snaps = [{"received_at": (T0 + timedelta(minutes=m, seconds=12)).isoformat(), "synthetic_f": 26000.0 + m - 20}
             for m in range(1, 30, 5)]
    snaps.append({"received_at": (T0 + timedelta(hours=3)).isoformat(), "synthetic_f": 1.0})
    a = alignment_check(bars, snaps)
    assert a["snapshots"] == 7 and a["matched_to_bar"] == 6
    assert a["seconds_into_minute_median"] == 12.0
    assert a["abs_diff_same_minute_median"] == 20.0 and a["abs_diff_previous_minute_median"] == 19.0


def test_demo_futures_sticky_oi():
    r = analyze_futures_bars(demo_futures_bars([date(2026, 12, 7)], gap_minutes=0, oi_update_every=5))
    assert r["bars"] == 375 and r["oi_stickiness_all"]["zero_change_pct"] > 70


def test_resolve_from_scrip_master(tmp_path):
    p = tmp_path / "m.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["SEM_EXM_EXCH_ID", "SEM_SEGMENT", "SEM_SMST_SECURITY_ID", "SEM_INSTRUMENT_NAME",
                    "SEM_TRADING_SYMBOL", "SEM_EXPIRY_DATE", "SM_SYMBOL_NAME"])
        w.writerow(["NSE", "D", "111", "FUTIDX", "NIFTY-Nov2026-FUT", "2026-11-24 14:30:00", "NIFTY"])
        w.writerow(["NSE", "D", "222", "FUTIDX", "NIFTY-Dec2026-FUT", "2026-12-29 14:30:00", "NIFTY"])
        w.writerow(["NSE", "D", "333", "FUTIDX", "NIFTY-Jan2027-FUT", "2027-01-26 14:30:00", "NIFTY"])
        w.writerow(["NSE", "D", "444", "FUTIDX", "BANKNIFTY-Dec2026-FUT", "2026-12-29 14:30:00", "BANKNIFTY"])
        w.writerow(["NSE", "D", "555", "OPTIDX", "NIFTY-Dec2026-26000-CE", "2026-12-15 14:30:00", "NIFTY"])
    assert resolve_futures_security_id(p, "NIFTY", date(2026, 12, 12))["security_id"] == "222"
    assert resolve_futures_security_id(p, "BANKNIFTY", date(2026, 12, 12))["security_id"] == "444"


def rb(i, label, strike, oi, typ="CE", close=10.0, iv=12.0):
    return RollingOptionBar(T0 + timedelta(minutes=i), label, typ, strike, 26000.0, close, close, close, close, 5.0, oi, iv)


def test_rolling_analysis_stickiness_rolls_and_missing():
    bars = [rb(0, "ATM", 26000.0, 100), rb(1, "ATM", 26000.0, 100), rb(2, "ATM", 26050.0, 300),
            rb(3, "ATM", 26050.0, 300), rb(4, "ATM", 26050.0, 350)]
    r = analyze_rolling(bars)
    assert r["oi_stickiness_contract_pct"] == 66.67 and r["oi_consecutive_pairs"] == 3
    row = r["per_label_day"][0]
    assert row["strike_rolls"] == 1 and row["distinct_strikes"] == 2 and row["missing_minutes"] == 370
    assert r["fields_missing_entirely"] == []
    r2 = analyze_rolling([rb(0, "ATM", 26000.0, None, iv=None)])
    assert set(r2["fields_missing_entirely"]) == {"oi", "iv"}


def test_span_summary():
    calls = [{"requested_days": 1, "requested_trading_days": 1, "trading_days_returned": 1},
             {"requested_days": 5, "requested_trading_days": 5, "trading_days_returned": 1},
             {"requested_days": 30, "requested_trading_days": 22, "error": "DH-905"}]
    s = span_summary(calls)
    assert s["largest_span_fully_returned"] == 1 and s["max_requested_calendar_days_ok"] == 5
    assert s["errors"][0]["requested_days"] == 30
    assert span_summary([]) == {"tested": False}
