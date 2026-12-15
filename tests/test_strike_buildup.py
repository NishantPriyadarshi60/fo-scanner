from fo_scanner.analytics.buildup import BuildupState
from fo_scanner.analytics.strike_buildup import LegPoint, band_strikes, compute_strike_buildup


def L(k, side, price, oi):
    return LegPoint(k, side, price, oi)


def test_four_states_and_counts():
    ref = [
        L(100, "CE", 10.0, 1000), L(100, "PE", 10.0, 1000),
        L(110, "CE", 10.0, 1000), L(110, "PE", 10.0, 1000),
    ]
    cur = [
        L(100, "CE", 11.0, 1200),  # long buildup
        L(100, "PE", 9.0, 1200),   # short buildup
        L(110, "CE", 11.0, 800),   # short covering
        L(110, "PE", 9.0, 800),    # long unwinding
    ]
    res = compute_strike_buildup(ref, cur)
    states = {(r.strike, r.side): r.state for r in res.rows}
    assert states[(100, "CE")] is BuildupState.LONG_BUILDUP
    assert states[(100, "PE")] is BuildupState.SHORT_BUILDUP
    assert states[(110, "CE")] is BuildupState.SHORT_COVERING
    assert states[(110, "PE")] is BuildupState.LONG_UNWINDING
    assert res.counts["total"]["long_buildup"] == 1
    assert res.counts["CE"]["short_covering"] == 1
    assert res.counts["PE"]["long_unwinding"] == 1
    assert sum(res.counts["total"].values()) == 4
    assert sum(res.counts["CE"].values()) + sum(res.counts["PE"].values()) == 4


def test_deltas_and_percentages():
    res = compute_strike_buildup([L(100, "CE", 20.0, 2000)], [L(100, "CE", 25.0, 2500)])
    row = res.rows[0].as_dict()
    assert row["price_delta"] == 5.0 and row["price_pct"] == 25.0
    assert row["oi_delta"] == 500 and row["oi_pct"] == 25.0
    assert row["state"] == "long_buildup"


def test_new_strike_and_missing_values_are_undefined_baseline():
    res = compute_strike_buildup(
        [L(100, "CE", 0.0, 1000)],
        [L(100, "CE", 5.0, 1100), L(120, "PE", 5.0, 100), L(130, "CE", None, 50)],
    )
    for row in res.rows:
        assert row.state is BuildupState.UNDEFINED_BASELINE
    assert res.counts["total"]["undefined_baseline"] == 3
    new = [r for r in res.rows if r.strike == 120][0]
    assert new.price_delta is None and new.oi_delta is None and new.oi_pct is None


def test_zero_baseline_oi_has_no_pct():
    res = compute_strike_buildup([L(100, "CE", 5.0, 0)], [L(100, "CE", 6.0, 100)])
    assert res.rows[0].oi_pct is None
    assert res.rows[0].state is BuildupState.UNDEFINED_BASELINE


def test_thresholds_passed_through():
    ref = [L(100, "CE", 100.0, 10000)]
    cur = [L(100, "CE", 100.3, 10100)]  # +0.3% price, +1% OI
    assert compute_strike_buildup(ref, cur).rows[0].state is BuildupState.NO_SIGNIFICANT_CHANGE
    loose = compute_strike_buildup(ref, cur, thresholds={"price_pct_threshold": 0.2})
    assert loose.rows[0].state is BuildupState.LONG_BUILDUP


def test_empty_inputs():
    res = compute_strike_buildup([], [])
    assert res.rows == ()
    assert sum(res.counts["total"].values()) == 0


def test_band_strikes():
    strikes = [100, 110, 120, 130, 140, 150]
    assert band_strikes(strikes, 124, 1) == {110.0, 120.0, 130.0}
    assert band_strikes(strikes, 99, 2) == {100.0, 110.0, 120.0}
    assert band_strikes(strikes, None, 1) == set(map(float, strikes))
    assert band_strikes([], 100, 3) == set()
