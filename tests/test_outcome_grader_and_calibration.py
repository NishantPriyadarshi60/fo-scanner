"""Tests for signal outcome grading, scorecards and GoCharting calibration helpers."""

from __future__ import annotations

import csv
import json
import threading
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from fo_scanner.dashboard.server import make_server
from fo_scanner.insights.demo_source import DemoChainSource
from fo_scanner.insights.service import InsightsService
from fo_scanner.market_calendar import IST
from fo_scanner.orderflow.calibration import (
    EXPORT_COLUMNS,
    compare_with_gocharting_csv,
    export_orderflow_bars_csv,
    read_bars_csv,
)
from fo_scanner.orderflow.outcome_grader import (
    grade_signal_against_bars,
    summarize_signal_outcomes,
)

DAY = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
AFTER_CLOSE = datetime(2026, 12, 18, 16, 0, tzinfo=IST)


def bars_from(path, start=DAY, symbol="NIFTY-Dec2026-FUT"):
    """path: list of (high, low, close). Bar i starts at start + i minutes."""
    out = []
    prev = path[0][2]
    for i, (h, lo, c) in enumerate(path):
        out.append({
            "symbol": symbol, "bar_ts": start + timedelta(minutes=i + 1),
            "open": prev, "high": h, "low": lo, "close": c,
            "volume": 100, "buy_vol": 60, "sell_vol": 40,
            "bar_delta": 20, "session_cvd": 20 * (i + 1),
            "poc": c, "vah": h, "val": lo, "oi_close": 1, "oi_delta": 0,
        })
        prev = c
    return out


def flat_path(n, price):
    return [(price + 1, price - 1, price)] * n


def sig(direction="LONG", entry=100.0, target=None, stop=None, ts=DAY):
    return {"signal_ts": ts, "direction": direction, "entry_ref": entry,
            "target_level": target, "invalidation_level": stop}


def test_long_target_hit_first_is_win():
    path = [(101, 99, 100)] * 5 + [(106, 100, 105)] + flat_path(60, 105)
    r = grade_signal_against_bars(sig(target=105, stop=95), bars_from(path), now=AFTER_CLOSE)
    assert r.outcome_status == "WIN" and r.first_hit == "TARGET"


def test_long_stop_hit_first_is_loss():
    path = [(101, 99, 100)] * 3 + [(100, 94, 95)] + [(110, 95, 108)] + flat_path(60, 108)
    r = grade_signal_against_bars(sig(target=105, stop=95), bars_from(path), now=AFTER_CLOSE)
    assert r.outcome_status == "LOSS" and r.first_hit == "INVALIDATION"


def test_both_hit_same_bar_is_conservative_loss():
    path = [(101, 99, 100)] * 2 + [(106, 94, 100)] + flat_path(60, 100)
    r = grade_signal_against_bars(sig(target=105, stop=95), bars_from(path), now=AFTER_CLOSE)
    assert r.outcome_status == "LOSS" and r.first_hit == "BOTH_SAME_BAR"


def test_short_target_and_stop():
    win = [(101, 99, 100)] * 4 + [(100, 94, 95)] + flat_path(60, 95)
    r = grade_signal_against_bars(sig("SHORT", target=95, stop=105), bars_from(win), now=AFTER_CLOSE)
    assert r.outcome_status == "WIN"
    loss = [(101, 99, 100)] * 4 + [(106, 100, 105)] + flat_path(60, 105)
    r = grade_signal_against_bars(sig("SHORT", target=95, stop=105), bars_from(loss), now=AFTER_CLOSE)
    assert r.outcome_status == "LOSS"


def test_returns_are_direction_signed():
    path = [(100 + i, 99 + i, 100 + i) for i in range(1, 70)]
    rl = grade_signal_against_bars(sig("LONG"), bars_from(path), now=AFTER_CLOSE)
    rs = grade_signal_against_bars(sig("SHORT"), bars_from(path), now=AFTER_CLOSE)
    assert rl.ret_30m > 0 and rs.ret_30m == -rl.ret_30m
    assert rl.outcome_status == "WIN" and rs.outcome_status == "LOSS"


def test_flat_after_session():
    r = grade_signal_against_bars(sig("LONG"), bars_from(flat_path(70, 100)), now=AFTER_CLOSE)
    assert r.outcome_status == "FLAT"
    assert r.ret_60m == 0


def test_pending_while_market_open_and_under_60m():
    path = flat_path(20, 100)
    now = DAY + timedelta(minutes=25)
    r = grade_signal_against_bars(sig("LONG", target=120, stop=80), bars_from(path), now=now)
    assert r.outcome_status == "PENDING"


def test_expired_eod_when_session_ends_before_30m():
    ts = datetime(2026, 12, 18, 15, 30, tzinfo=IST)
    path = flat_path(14, 100)
    r = grade_signal_against_bars(sig("LONG", ts=ts), bars_from(path, start=ts), now=AFTER_CLOSE)
    assert r.outcome_status == "EXPIRED_EOD"


def test_same_day_cutoff_ignores_other_days_and_prior_bars():
    prior = [{"bar_ts": DAY - timedelta(minutes=5), "high": 200, "low": 50, "close": 150}]
    same = bars_from(flat_path(70, 100))
    nxt = [{**b, "bar_ts": b["bar_ts"] + timedelta(days=1), "high": 200, "low": 50} for b in same]
    r = grade_signal_against_bars(sig("LONG", target=150, stop=60), prior + same + nxt, now=AFTER_CLOSE)
    assert r.outcome_status == "FLAT"
    assert r.first_hit is None


def test_summarize_signal_outcomes():
    rows = [
        {"setup_type": "A1", "tier": "A", "outcome_status": "WIN", "ret_15m": 5, "ret_30m": 12, "ret_60m": 15},
        {"setup_type": "A1", "tier": "A", "outcome_status": "LOSS", "ret_15m": -2, "ret_30m": -6, "ret_60m": -4},
        {"setup_type": "B2", "tier": "B", "outcome_status": "FLAT", "ret_15m": 0, "ret_30m": 1, "ret_60m": 0},
        {"setup_type": "B2", "tier": "B", "outcome_status": "PENDING"},
    ]
    sc = summarize_signal_outcomes(rows)
    assert sc["total_signals"] == 4 and sc["graded"] == 3 and sc["pending"] == 1
    assert sc["win_rate_pct"] == 50.0
    assert sc["profit_factor"] == pytest.approx(13 / 6, rel=1e-2)
    assert sc["by_setup_type"]["A1"]["wins"] == 1 and sc["by_setup_type"]["B2"]["pending"] == 1
    assert sc["by_tier"]["A"]["total"] == 2
    empty = summarize_signal_outcomes([])
    assert empty["total_signals"] == 0 and empty["win_rate_pct"] == 0.0


def _research_dec18_bars():
    p = Path("/workspace/gex_research/nifty_fut_1m.csv")
    if not p.exists():
        pytest.skip("research CSV not available")
    out = []
    cvd = 0
    with p.open() as fh:
        for row in csv.DictReader(fh):
            if not row["ts"].startswith("2026-12-18"):
                continue
            ts = datetime.fromisoformat(row["ts"])
            o, h, lo, c = (float(row[k]) for k in ("open", "high", "low", "close"))
            vol = int(float(row["volume"]))
            delta = vol if c >= o else -vol
            cvd += delta
            out.append({"symbol": "NIFTY-Dec2026-FUT", "bar_ts": ts, "open": o, "high": h, "low": lo,
                        "close": c, "volume": vol, "buy_vol": None, "sell_vol": None,
                        "bar_delta": delta, "session_cvd": cvd, "poc": c, "vah": h, "val": lo,
                        "oi_close": int(float(row["oi"])), "oi_delta": None})
    return out


def test_end_to_end_replay_dec18_real_bars():
    bars = _research_dec18_bars()
    assert len(bars) > 300
    by_ts = {b["bar_ts"].strftime("%H:%M"): b for b in bars}
    graded = []
    for hhmm, direction, setup, tier in [
        ("10:00", "LONG", "PUT_WALL_ABSORPTION", "A"),
        ("11:30", "SHORT", "CALL_WALL_REJECTION", "B"),
        ("13:00", "LONG", "FLIP_RECLAIM", "A"),
        ("15:30", "SHORT", "LATE_SESSION", "B"),
    ]:
        entry = by_ts[hhmm]["close"]
        s = {"signal_ts": by_ts[hhmm]["bar_ts"], "direction": direction, "entry_ref": entry,
             "target_level": entry + (40 if direction == "LONG" else -40),
             "invalidation_level": entry - (25 if direction == "LONG" else -25),
             "setup_type": setup, "tier": tier}
        r = grade_signal_against_bars(s, bars, now=AFTER_CLOSE)
        assert r.outcome_status in {"WIN", "LOSS", "FLAT", "EXPIRED_EOD"}
        graded.append({**s, **r.to_dict()})
    assert graded[-1]["outcome_status"] in {"EXPIRED_EOD", "WIN", "LOSS", "FLAT"}
    sc = summarize_signal_outcomes(graded)
    assert sc["total_signals"] == 4 and sc["pending"] == 0
    assert set(sc["by_setup_type"]) == {"PUT_WALL_ABSORPTION", "CALL_WALL_REJECTION", "FLIP_RECLAIM", "LATE_SESSION"}


def test_export_and_compare_identical(tmp_path):
    bars = bars_from([(101 + i, 99 + i, 100 + i) for i in range(30)])
    for i, b in enumerate(bars):
        b["bar_delta"] = 20 + (i % 7) * 3 - (i % 3) * 5
        b["session_cvd"] = sum(x["bar_delta"] for x in bars[: i + 1])
    ours = export_orderflow_bars_csv(bars, tmp_path / "ours.csv")
    with ours.open() as fh:
        header = next(csv.reader(fh))
    assert header == EXPORT_COLUMNS
    gc = tmp_path / "gc.csv"
    with gc.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Timestamp", "Open", "High", "Low", "Close", "Volume", "Delta", "CVD"])
        for b in bars:
            w.writerow([b["bar_ts"].strftime("%Y-%m-%d %H:%M:%S"), b["open"], b["high"], b["low"],
                        b["close"], b["volume"], b["bar_delta"], b["session_cvd"]])
    res = compare_with_gocharting_csv(read_bars_csv(ours), gc)
    assert res["matched_bars"] == 30
    assert res["delta_pearson_r"] == pytest.approx(1.0)
    assert res["cvd_pearson_r"] == pytest.approx(1.0)
    assert res["delta_sign_agreement_pct"] == 100.0
    assert res["mean_abs_delta_error"] == 0


def test_compare_detects_diverging_bars(tmp_path):
    bars = bars_from(flat_path(10, 100))
    gc = tmp_path / "gc.csv"
    with gc.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "delta"])
        for i, b in enumerate(bars):
            d = -b["bar_delta"] if i in (2, 7) else b["bar_delta"]
            w.writerow([b["bar_ts"].isoformat(), d])
    res = compare_with_gocharting_csv(bars, gc, top_n=5)
    assert res["matched_bars"] == 10
    assert res["delta_sign_agreement_pct"] == 80.0
    top = {d["bar_ts_ist"][-5:] for d in res["top_diverging_bars"][:2]}
    assert top == {bars[2]["bar_ts"].strftime("%H:%M"), bars[7]["bar_ts"].strftime("%H:%M")}
    assert len(res["top_diverging_bars"]) == 5


def test_dashboard_gex_orderflow_includes_scorecard():
    svc = InsightsService(DemoChainSource())
    server = make_server(svc, host="127.0.0.1", port=0)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        port = server.server_address[1]
        with urllib.request.urlopen("http://127.0.0.1:%d/api/gex-orderflow?underlying=NIFTY" % port, timeout=10) as r:
            payload = json.loads(r.read())
        assert "scorecard" in payload
        assert payload["scorecard"]["total_signals"] == 0
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=10) as r:
            assert b"gex-scorecard" in r.read()
    finally:
        server.shutdown()
        server.server_close()
