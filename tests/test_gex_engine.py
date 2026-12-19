"""Tests for the Live Dealer GEX & Black-Scholes Zero-Gamma Flip Engine."""

from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path

from fo_scanner.market_calendar import IST
from fo_scanner.orderflow.gex_engine import bs_gamma, compute_gex_profile


def test_exact_gex_formula_no_lot_size_multiplication():
    """Verify Call/Put GEX matches exact formula using Dhan OI-in-shares (NO 65x multiplier)."""
    spot = 25000.0
    gamma = 0.0004
    ce_oi = 650_000  # already in shares (10,000 lots * 65)
    pe_oi = 1_300_000  # already in shares (20,000 lots * 65)

    legs = [
        {"strike": 25000.0, "option_type": "CE", "oi": ce_oi, "gamma": gamma, "iv": 13.0},
        {"strike": 25000.0, "option_type": "PE", "oi": pe_oi, "gamma": gamma, "iv": 13.0},
    ]
    prof = compute_gex_profile(
        legs,
        spot=spot,
        expiry=date(2026, 12, 22),
        as_of=datetime(2026, 12, 18, 11, 0, tzinfo=IST),
    )

    expected_call = +gamma * ce_oi * (spot ** 2) * 0.01 / 1e7  # +162.5 Cr
    expected_put = -gamma * pe_oi * (spot ** 2) * 0.01 / 1e7  # -325.0 Cr

    assert math.isclose(prof.total_call_gex_cr, expected_call, rel_tol=1e-6)
    assert math.isclose(prof.total_put_gex_cr, expected_put, rel_tol=1e-6)
    assert math.isclose(prof.net_gex_cr, expected_call + expected_put, rel_tol=1e-6)
    assert prof.call_gamma_wall == 25000.0
    assert prof.put_gamma_wall == 25000.0


def test_bs_zero_gamma_flip_and_regime_classification():
    """Put OI concentrated at 25500, Call OI concentrated at 26000 -> flip between 25500 and 26000."""
    legs = [
        {"strike": 25500.0, "option_type": "PE", "oi": 5_000_000, "iv": 14.0},
        {"strike": 25500.0, "option_type": "CE", "oi": 500_000, "iv": 14.0},
        {"strike": 25750.0, "option_type": "PE", "oi": 2_000_000, "iv": 13.5},
        {"strike": 25750.0, "option_type": "CE", "oi": 2_000_000, "iv": 13.5},
        {"strike": 26000.0, "option_type": "PE", "oi": 500_000, "iv": 13.0},
        {"strike": 26000.0, "option_type": "CE", "oi": 6_000_000, "iv": 13.0},
    ]
    expiry = date(2026, 12, 22)
    as_of = datetime(2026, 12, 18, 10, 30, tzinfo=IST)

    # Spot high (25950) -> ABOVE_FLIP
    p_hi = compute_gex_profile(legs, spot=25950.0, expiry=expiry, as_of=as_of)
    assert p_hi.zero_gamma_flip is not None
    assert 25550.0 < p_hi.zero_gamma_flip < 25950.0
    assert p_hi.flip_method == "black_scholes"
    assert p_hi.gex_regime == "ABOVE_FLIP"
    assert p_hi.call_gamma_wall == 26000.0
    assert p_hi.put_gamma_wall == 25500.0
    assert p_hi.call_oi_wall == 26000.0
    assert p_hi.put_oi_wall == 25500.0
    assert p_hi.distance_to_flip_pts is not None and p_hi.distance_to_flip_pts > 0

    # Spot low (25520) -> BELOW_FLIP
    p_lo = compute_gex_profile(legs, spot=25520.0, expiry=expiry, as_of=as_of)
    assert p_lo.zero_gamma_flip is not None
    assert p_lo.gex_regime == "BELOW_FLIP"
    assert p_lo.distance_to_flip_pts is not None and p_lo.distance_to_flip_pts < 0


def test_0dte_near_expiry_does_not_divide_by_zero():
    """On expiry day at 15:28 IST (2 minutes before close), BS gamma and flip stay finite."""
    legs = [
        {"strike": 25700.0, "option_type": "PE", "oi": 3_000_000, "iv": 18.0},
        {"strike": 25800.0, "option_type": "CE", "oi": 3_500_000, "iv": 18.0},
    ]
    prof = compute_gex_profile(
        legs,
        spot=25760.0,
        expiry=date(2026, 12, 18),
        as_of=datetime(2026, 12, 18, 15, 28, tzinfo=IST),
    )
    assert math.isfinite(prof.net_gex_cr)
    assert bs_gamma(25760.0, 25750.0, 1e-6, 0.18) > 0
    d = prof.to_dict(strike_band=10)
    assert d["gex_regime"] in {"ABOVE_FLIP", "BELOW_FLIP"}
    assert len(d["strikes"]) == 2


def test_dec18_empirical_profile_consistency():
    """If /workspace/gex_research/dec18_profile.json is present, verify wall & sign consistency."""
    p = Path("/workspace/gex_research/dec18_profile.json")
    if not p.exists():
        return
    data = json.loads(p.read_text(encoding="utf-8"))
    snap = data[0]
    spot = float(snap["spot"])
    # Back-compute exact per-strike gamma from call/put GEX & OI to validate our aggregation & walls
    factor = (spot * spot) * 0.01 / 1e7
    legs = []
    for row in snap["strikes"]:
        k = float(row["strike"])
        ce_oi = float(row["ce_oi"])
        pe_oi = float(row["pe_oi"])
        ce_g = (float(row["call_gex_cr"]) / (ce_oi * factor)) if ce_oi > 0 else 0.0
        pe_g = (abs(float(row["put_gex_cr"])) / (pe_oi * factor)) if pe_oi > 0 else 0.0
        legs.append({"strike": k, "option_type": "CE", "oi": ce_oi, "gamma": ce_g, "iv": 12.0})
        legs.append({"strike": k, "option_type": "PE", "oi": pe_oi, "gamma": pe_g, "iv": 12.0})

    prof = compute_gex_profile(
        legs,
        spot=spot,
        expiry=date(2026, 12, 22),
        as_of=datetime(2026, 12, 18, 9, 30, 32, tzinfo=IST),
    )
    assert prof.call_gamma_wall == float(snap["call_gamma_wall"])
    assert prof.put_gamma_wall == float(snap["put_gamma_wall"])
    assert prof.gex_regime == "ABOVE_FLIP"
