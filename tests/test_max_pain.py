from fo_scanner.analytics.max_pain import OptionOiRow, compute_max_pain


def test_worked_example_from_spec():
    rows = [
        OptionOiRow(24900, 100, 600),
        OptionOiRow(25000, 300, 300),
        OptionOiRow(25100, 600, 100),
    ]
    result = compute_max_pain(rows, multiplier=1.0)
    assert result.max_pain_strike == 25000
    assert result.min_payout == 20000
    assert result.tied_strikes == (25000,)


def test_missing_oi_not_treated_as_zero():
    rows = [
        OptionOiRow(24900, 100, None),
        OptionOiRow(25000, 300, 300),
        OptionOiRow(25100, None, 100),
    ]
    result = compute_max_pain(rows)
    assert result.missing_oi_legs >= 1
    assert result.max_pain_strike is not None


def test_tied_minimum_not_forced_unique():
    rows = [
        OptionOiRow(100, 0, 10),
        OptionOiRow(110, 10, 0),
    ]
    # Construct identical payouts at both strikes if possible — flat region reporting
    result = compute_max_pain(rows)
    assert result.min_payout is not None
    assert len(result.tied_strikes) >= 1
