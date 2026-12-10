from fo_scanner.analytics.synthetic_forward import StrikeQuote, compute_synthetic_forward


def test_parity_flat_book():
    # Spot 100; ATM 100; call mid 5, put mid 5 → F = 100
    rows = [
        StrikeQuote(95, 8.0, 8.2, 2.9, 3.1),
        StrikeQuote(100, 4.9, 5.1, 4.9, 5.1),
        StrikeQuote(105, 2.9, 3.1, 7.9, 8.1),
    ]
    # Force clean mids: rebuild with exact mids via equal bid=ask
    rows = [
        StrikeQuote(95, 8.0, 8.0, 3.0, 3.0),   # F = 95+8-3 = 100
        StrikeQuote(100, 5.0, 5.0, 5.0, 5.0),  # F = 100
        StrikeQuote(105, 3.0, 3.0, 8.0, 8.0),  # F = 105+3-8 = 100
    ]
    r = compute_synthetic_forward(rows, spot=100.0, band_strikes=2)
    assert r.synthetic_f == 100.0
    assert r.atm_strike == 100.0
    assert r.basis == 0.0
    assert r.n_strikes_used == 3


def test_atm_follows_forward_not_spot():
    # Spot stale at 100 but options imply F≈110
    rows = [
        StrikeQuote(100, 12.0, 12.0, 2.0, 2.0),  # F=110
        StrikeQuote(105, 8.0, 8.0, 3.0, 3.0),    # F=110
        StrikeQuote(110, 5.0, 5.0, 5.0, 5.0),    # F=110
    ]
    r = compute_synthetic_forward(rows, spot=100.0, band_strikes=2)
    assert r.synthetic_f == 110.0
    assert r.atm_strike == 110.0
    assert r.basis == 10.0


def test_rejects_crossed_quotes():
    rows = [StrikeQuote(100, 6.0, 5.0, 5.0, 5.0)]  # call ask < bid
    r = compute_synthetic_forward(rows, spot=100.0)
    assert r.synthetic_f is None
