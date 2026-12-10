from fo_scanner.analytics.buildup import BuildupState, classify_buildup


def test_long_buildup():
    # +1% price, OI doubles → long buildup
    assert (
        classify_buildup(101, 100, 200, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.LONG_BUILDUP
    )


def test_short_buildup():
    assert (
        classify_buildup(99, 100, 200, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.SHORT_BUILDUP
    )


def test_short_covering():
    assert (
        classify_buildup(101, 100, 50, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.SHORT_COVERING
    )


def test_long_unwinding():
    assert (
        classify_buildup(99, 100, 50, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.LONG_UNWINDING
    )


def test_missing_oi_never_zero():
    assert (
        classify_buildup(101, 100, None, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.UNDEFINED_BASELINE
    )


def test_zero_current_price_undefined():
    # price_t == 0 must not classify as Short Buildup
    assert (
        classify_buildup(0, 100, 200, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.UNDEFINED_BASELINE
    )


def test_zero_previous_price_undefined():
    # Untraded / stale strikes often report previous price 0 — not long buildup.
    assert (
        classify_buildup(10, 0, 200, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.UNDEFINED_BASELINE
    )


def test_missing_previous_price_undefined():
    assert (
        classify_buildup(10, None, 200, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.UNDEFINED_BASELINE
    )


def test_noise_is_no_significant_change():
    # +0.1% price move below 0.5% threshold
    assert (
        classify_buildup(100.1, 100.0, 101, 100, price_pct_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.NO_SIGNIFICANT_CHANGE
    )


def test_zero_thresholds_no_change_is_no_significant_change():
    assert (
        classify_buildup(
            100, 100, 100, 100,
            price_pct_threshold=0, oi_abs_threshold=0, oi_pct_threshold=0,
        )
        == BuildupState.NO_SIGNIFICANT_CHANGE
    )


def test_zero_thresholds_real_moves_still_classified():
    assert (
        classify_buildup(
            101, 100, 200, 100,
            price_pct_threshold=0, oi_abs_threshold=0, oi_pct_threshold=0,
        )
        == BuildupState.LONG_BUILDUP
    )
    # Price moved, OI unchanged → still no significant change
    assert (
        classify_buildup(
            101, 100, 100, 100,
            price_pct_threshold=0, oi_abs_threshold=0, oi_pct_threshold=0,
        )
        == BuildupState.NO_SIGNIFICANT_CHANGE
    )
