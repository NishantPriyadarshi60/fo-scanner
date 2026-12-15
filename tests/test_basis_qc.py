from datetime import datetime, timedelta

from fo_scanner.analytics.basis_qc import BasisPoint, BasisQcConfig, evaluate_basis_qc
from fo_scanner.market_calendar import IST

T0 = datetime(2026, 12, 11, 10, 0, tzinfo=IST)


def series(bases, spot=25900.0, stale=(), missing=()):
    out = []
    for i, b in enumerate(bases):
        f = None if i in missing else spot + b
        out.append(BasisPoint(T0 + timedelta(minutes=i), f, spot, i in stale))
    return out


def codes(res):
    return {r["code"] for r in res["reasons"]}


def test_clean_series_is_ok():
    res = evaluate_basis_qc(series([20 + 0.3 * (i % 3) for i in range(30)]), days_to_expiry=4.0)
    assert res["status"] == "ok" and res["reasons"] == []
    assert res["stats"]["anomalies"] == 0
    assert "not a trading signal" in res["purpose"]


def test_empty_window_warns():
    res = evaluate_basis_qc([])
    assert res["status"] == "warn" and codes(res) == {"no_data"}
    assert res["latest"] is None and res["series"] == []


def test_jump_on_latest_is_alert():
    bases = [20.0 + 0.2 * (i % 4) for i in range(20)] + [95.0]
    res = evaluate_basis_qc(series(bases), days_to_expiry=4.0)
    assert res["status"] == "alert"
    assert "basis_jump_latest" in codes(res)
    assert res["series"][-1]["jump"] is True
    assert res["stats"]["anomalies"] == 1


def test_earlier_jump_is_warn_and_does_not_poison_median():
    bases = [20.0] * 12 + [-150.0] + [20.0] * 12
    res = evaluate_basis_qc(series(bases), days_to_expiry=4.0)
    assert res["status"] == "warn"
    assert codes(res) == {"basis_jumps_in_window"}
    assert res["stats"]["anomalies"] == 1
    assert res["series"][-1]["jump"] is False


def test_spot_stale_warns_and_is_not_counted_as_jump():
    bases = [20.0] * 10 + [300.0, 310.0]
    res = evaluate_basis_qc(series(bases, stale={10, 11}), days_to_expiry=4.0)
    assert "spot_stale" in codes(res)
    assert res["stats"]["anomalies"] == 0
    assert res["stats"]["stale_points"] == 2
    assert "extreme_basis" not in codes(res)  # level checks skipped while spot is stale
    assert res["status"] == "warn"


def test_missing_synthetic_f_latest_is_alert():
    res = evaluate_basis_qc(series([20.0] * 5, missing={4}))
    assert res["status"] == "alert" and "synthetic_f_missing" in codes(res)
    assert res["latest"]["basis"] is None


def test_frequent_missing_synthetic_f_warns():
    res = evaluate_basis_qc(series([20.0] * 10, missing={1, 3, 5}), days_to_expiry=4.0)
    assert codes(res) == {"synthetic_f_gaps"}
    assert res["stats"]["missing_synthetic_f"] == 3


def test_spot_missing_alert():
    pts = [BasisPoint(T0, 25920.0, None, False)]
    res = evaluate_basis_qc(pts)
    assert res["status"] == "alert" and "spot_missing" in codes(res)


def test_carry_adjusted_level_check():
    spot = 25900.0
    # 30 days to expiry, +0.55% basis ≈ 6.7% annualised → normal carry.
    ok = evaluate_basis_qc(series([0.0055 * spot] * 6), days_to_expiry=30.0)
    assert ok["status"] == "ok"
    assert 6.0 < ok["stats"]["annualised_basis_pct"] < 7.5
    # 2 days to expiry, same +0.55% → ~100% annualised → alert.
    bad = evaluate_basis_qc(series([0.0055 * spot] * 6), days_to_expiry=2.0)
    assert "extreme_basis" in codes(bad) and bad["status"] == "alert"
    # Moderate backwardation beyond warn range.
    warn = evaluate_basis_qc(series([-0.005 * spot] * 6), days_to_expiry=30.0)
    assert "wide_basis" in codes(warn) and warn["status"] == "warn"
    # Tiny basis on expiry day is not flagged even if annualised looks big.
    tiny = evaluate_basis_qc(series([5.0] * 6), days_to_expiry=0.1)
    assert tiny["status"] == "ok"


def test_flat_thresholds_without_days():
    spot = 25900.0
    res = evaluate_basis_qc(series([0.02 * spot] * 3))
    assert "extreme_basis" in codes(res)
    res = evaluate_basis_qc(series([0.008 * spot] * 3))
    assert "wide_basis" in codes(res) and res["status"] == "warn"


def test_custom_config_jump_floor():
    bases = [20.0] * 10 + [32.0]
    assert evaluate_basis_qc(series(bases), days_to_expiry=4.0)["status"] == "ok"
    res = evaluate_basis_qc(series(bases), BasisQcConfig(jump_abs_floor=5.0), days_to_expiry=4.0)
    assert res["status"] == "alert"
