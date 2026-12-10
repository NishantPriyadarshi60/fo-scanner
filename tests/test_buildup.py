from fo_scanner.analytics.buildup import BuildupState, classify_buildup


def test_long_buildup():
    assert (
        classify_buildup(100, 99, 200, 100, price_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.LONG_BUILDUP
    )


def test_short_buildup():
    assert (
        classify_buildup(98, 100, 200, 100, price_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.SHORT_BUILDUP
    )


def test_short_covering():
    assert (
        classify_buildup(100, 99, 50, 100, price_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.SHORT_COVERING
    )


def test_long_unwinding():
    assert (
        classify_buildup(98, 100, 50, 100, price_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.LONG_UNWINDING
    )


def test_missing_oi_never_zero():
    assert (
        classify_buildup(100, 99, None, 100, price_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.UNDEFINED_BASELINE
    )


def test_noise_is_no_significant_change():
    assert (
        classify_buildup(100.1, 100.0, 101, 100, price_threshold=0.5, oi_abs_threshold=25)
        == BuildupState.NO_SIGNIFICANT_CHANGE
    )
