from fo_scanner.providers.dhan_adapter import _parse_leg


def test_oi_change_derived_from_previous_oi():
    leg = _parse_leg(
        25000.0,
        "CE",
        {
            "security_id": 1,
            "last_price": 100,
            "oi": 1500,
            "previous_oi": 1000,
            "previous_close_price": 95.5,
            "average_price": 98.0,
            "greeks": {},
        },
    )
    assert leg is not None
    assert leg.oi == 1500
    assert leg.previous_oi == 1000
    assert leg.oi_change == 500
    assert leg.previous_close_price == 95.5
    assert leg.average_price == 98.0


def test_explicit_oi_change_wins_if_present():
    leg = _parse_leg(
        25000.0,
        "PE",
        {"oi": 10, "previous_oi": 5, "oi_change": 99, "greeks": {}},
    )
    assert leg is not None
    assert leg.oi_change == 99


def test_missing_previous_oi_leaves_change_none():
    leg = _parse_leg(25000.0, "CE", {"oi": 10, "greeks": {}})
    assert leg is not None
    assert leg.previous_oi is None
    assert leg.oi_change is None
