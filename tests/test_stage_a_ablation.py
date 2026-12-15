from datetime import date, datetime, timedelta

import pytest

from fo_scanner.ablation.calendar import approx_weekly_expiry, in_settlement_window, regime_tags
from fo_scanner.ablation.dataset import rebuild_snapshots
from fo_scanner.ablation.demo import demo_history
from fo_scanner.ablation.features import M2_FEATURES, bs_greeks, build_samples, option_features
from fo_scanner.ablation.pipeline import run_stage_a
from fo_scanner.ablation.report import to_markdown
from fo_scanner.ablation.runner import AblationConfig, run_ablation
from fo_scanner.ablation.stats import OLS
from fo_scanner.market_calendar import IST
from fo_scanner.providers.dhan_history import MinuteBar, RollingOptionBar

T0 = datetime(2026, 11, 3, 9, 15, tzinfo=IST)
FAST = AblationConfig(min_train_days=6, test_block_days=3, bootstrap=200, placebo=40, seed=3)


def rb(minute, label, typ, strike, oi, close=10.0, iv=12.0, spot=25810.0, day=T0):
    return RollingOptionBar(day + timedelta(minutes=minute), label, typ, strike, spot, close, close, close, close, 1.0, oi, iv)


def test_calendar_rules():
    assert approx_weekly_expiry(date(2026, 11, 2)) == date(2026, 11, 3)  # Tuesday regime
    assert approx_weekly_expiry(date(2025, 8, 18)) == date(2025, 8, 21)  # Thursday before Sep 2025
    assert approx_weekly_expiry(date(2026, 11, 4), {date(2026, 11, 9)}) == date(2026, 11, 9)
    assert in_settlement_window(datetime(2026, 11, 3, 15, 10, tzinfo=IST), date(2026, 11, 3))
    assert not in_settlement_window(datetime(2026, 11, 3, 14, 59, tzinfo=IST), date(2026, 11, 3))
    assert regime_tags(date(2026, 12, 8)) == {"expiry_weekday": "tue_expiry", "settlement": "post_2026-12-07"}
    assert regime_tags(date(2025, 1, 2))["expiry_weekday"] == "thu_expiry"


def test_rebuild_uses_per_bar_strike_not_label():
    bars = [rb(0, "ATM", "CE", 25800.0, 100), rb(1, "ATM", "CE", 25850.0, 200),  # ATM label rolls
            rb(1, "ATM-1", "CE", 25800.0, 110),                                   # same contract, new label
            rb(1, "ATM+1", "CE", 25800.0, 999),                                   # conflicting duplicate
            RollingOptionBar(T0, "ATM", "PE", None, 25800.0, 1, 1, 1, 1, 1, 1, 1)]
    days, st = rebuild_snapshots(bars, [MinuteBar(T0, 1, 1, 1, 25830.0, 1, 5e6)])
    snaps = days[date(2026, 11, 3)]
    assert len(snaps) == 2
    assert snaps[1].legs[(25800.0, "CE")].oi == 110 and snaps[1].legs[(25800.0, "CE")].label == "ATM-1"
    assert st.conflicting_labels == 1 and st.dropped_no_strike == 1 and st.futures_minutes_matched == 1
    assert snaps[0].fut_close == 25830.0 and snaps[0].spot == 25810.0


def test_option_features_imbalance_and_missing_oi():
    days, _ = rebuild_snapshots([
        rb(0, "ATM", "CE", 25800.0, 1000), rb(0, "ATM", "PE", 25800.0, 1000),
        rb(5, "ATM", "CE", 25800.0, 1000), rb(5, "ATM", "PE", 25800.0, 1200),
    ])
    s = days[date(2026, 11, 3)]
    f = option_features(s[0], s[1], band=2, expiry=date(2026, 11, 3))
    assert f["oi_imb"] == pytest.approx(200 / 2000 * 100)
    assert set(f) == set(M2_FEATURES)
    days2, _ = rebuild_snapshots([rb(0, "ATM", "CE", 25800.0, None), rb(5, "ATM", "CE", 25800.0, None)])
    s2 = days2[date(2026, 11, 3)]
    assert option_features(s2[0], s2[1], 2, date(2026, 11, 3)) is None


def test_bs_greeks_sane():
    d, g, th = bs_greeks(26000, 26000, 7 / 365, 0.12, True)
    assert 0.45 < d < 0.6 and g > 0 and th < 0
    assert bs_greeks(26000, 26000, 0, 0.12, True) is None


@pytest.mark.parametrize("w,h", [(5, 5), (15, 15), (5, 15)])
def test_samples_windows_and_label(w, h):
    ob, fb, _ = demo_history(2, band=2, minutes_per_day=120)
    days, _ = rebuild_snapshots(ob, fb)
    rows, st, info = build_samples(days, window=w, horizon=h, band=2)
    assert rows and info["label_source"] == "futures_close" and info["futures_oi_available"]
    assert all(r.minute >= w and r.minute % h == 0 for r in rows)
    assert all(set(r.x) >= {"ret_w", "fut_doi_pct", "oi_imb"} for r in rows)
    assert st.kept == len(rows) and st.no_label > 0  # tail of each day has no forward bar


def test_spot_label_fallback_without_futures():
    ob, _, _ = demo_history(1, band=2, minutes_per_day=60, with_futures=False)
    rows, _, info = build_samples(rebuild_snapshots(ob)[0], window=5, horizon=5)
    assert info["label_source"].startswith("spot") and not info["futures_oi_available"]
    assert rows and "fut_doi_pct" not in rows[0].x


def test_settlement_window_excluded_on_expiry_day():
    day = datetime(2026, 11, 3, 9, 15, tzinfo=IST)  # Tuesday = expiry
    bars = []
    for m in range(330, 375):  # 14:45..15:29
        for typ in ("CE", "PE"):
            bars.append(rb(m, "ATM", typ, 25800.0, 1000 + m, day=day))
    rows, st, _ = build_samples(rebuild_snapshots(bars)[0], window=5, horizon=5)
    assert st.settlement_excluded > 0
    assert all(r.ts.time() < datetime(2026, 1, 1, 14, 55).time() for r in rows)


def test_flat_prices_and_short_series():
    bars = [rb(m, "ATM", t, 25800.0, 1000) for m in range(40) for t in ("CE", "PE")]
    rows, _, _ = build_samples(rebuild_snapshots(bars)[0], window=5, horizon=5)
    assert rows and all(r.y == 0 and r.x["ret_w"] == 0 for r in rows)
    res = run_ablation(rows, futures_oi=False, cfg=FAST)
    assert res["status"] == "INSUFFICIENT_DATA"
    assert res["models"]["M1"]["status"] == "NOT_RUN" and res["models"]["M2"]["status"] == "INSUFFICIENT_DATA"


def test_ols_recovers_coefficients():
    X = [[i, (i * 7) % 5] for i in range(50)]
    y = [3 + 2 * a - b for a, b in X]
    m = OLS(ridge=0).fit(X, y)
    assert m.predict([[10, 1]])[0] == pytest.approx(22, abs=1e-6)


def _run(signal):
    ob, fb, meta = demo_history(14, band=3, signal=signal, seed=22, minutes_per_day=240, with_futures=False)
    return run_stage_a(ob, fb, meta=meta, windows=(5,), horizons=(5,), band=3, cfg=FAST)


def test_null_world_does_not_pass_and_report_is_honest():
    rep = _run(0.0)
    m2 = rep["runs"][0]["result"]["models"]["M2"]
    assert m2["status"] == "FAIL_A"
    assert rep["runs"][0]["result"]["models"]["M1"]["status"] == "NOT_RUN"
    assert rep["verdict"].startswith("NO_FEATURE_PASSES_A")
    md = to_markdown(rep).lower()
    for word in ("bullish", "bearish", "confidence", "probability of", "win rate"):
        assert word not in md
    assert "no bid/ask" in md and rep["data"]["has_bid_ask"] is False and rep["data"]["price_source"] == "close"


def test_injected_oi_signal_beats_m0_and_placebo():
    rep = _run(2.0)
    m2 = rep["runs"][0]["result"]["models"]["M2"]
    assert m2["mse_gain_vs_m0"] > 0 and m2["bootstrap_ci95"][0] > 0
    assert m2["placebo_p_raw"] < 0.05 and m2["status"] == "PASS_A"
    assert rep["n_tests"] == 1 and rep["verdict"].startswith("SOME_FEATURES_PASS_A")


def test_placebo_shuffles_oi_only_across_days():
    import random

    from fo_scanner.ablation.runner import _placebo_matrix

    ob, fb, _ = demo_history(4, band=2, minutes_per_day=60)
    rows, _, _ = build_samples(rebuild_snapshots(ob, fb)[0], window=5, horizon=5, band=2)
    feats = ("ret_w", "oi_imb")
    X = _placebo_matrix(rows, feats, {"oi_imb"}, random.Random(1))
    assert [x[0] for x in X] == [r.x["ret_w"] for r in rows]  # price features untouched
    moved = sum(1 for x, r in zip(X, rows) if x[1] != r.x["oi_imb"])
    assert moved > len(rows) * 0.8
