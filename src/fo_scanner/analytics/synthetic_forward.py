"""Synthetic futures from put-call parity near ATM.

F ≈ K + mid(Call) − mid(Put), then median across ATM ±N strikes.
ATM for options analytics = strike nearest F (not nearest spot).
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median


@dataclass(frozen=True)
class StrikeQuote:
    strike: float
    call_bid: float | None
    call_ask: float | None
    put_bid: float | None
    put_ask: float | None


@dataclass(frozen=True)
class SyntheticForwardResult:
    synthetic_f: float | None
    atm_strike: float | None
    basis: float | None  # F − spot
    n_strikes_used: int
    per_strike_f: tuple[tuple[float, float], ...]  # (K, F_k)


def _mid(bid: float | None, ask: float | None) -> float | None:
    if bid is None or ask is None:
        return None
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    return 0.5 * (bid + ask)


def _implied_f(row: StrikeQuote) -> float | None:
    c = _mid(row.call_bid, row.call_ask)
    p = _mid(row.put_bid, row.put_ask)
    if c is None or p is None:
        return None
    return row.strike + c - p


def compute_synthetic_forward(
    rows: list[StrikeQuote],
    *,
    spot: float | None,
    band_strikes: int = 2,
) -> SyntheticForwardResult:
    """Median synthetic F over strikes near an initial ATM guess.

    Initial centre: strike nearest spot if spot given, else median listed strike.
    Then refine ATM as strike nearest the median F.
    """
    if not rows:
        return SyntheticForwardResult(None, None, None, 0, ())

    strikes = sorted({r.strike for r in rows})
    by_k = {r.strike: r for r in rows}

    if spot is not None:
        centre = min(strikes, key=lambda k: abs(k - spot))
    else:
        centre = strikes[len(strikes) // 2]

    # Prefer strikes within ±band_strikes steps of centre on the listed grid
    centre_idx = strikes.index(centre)
    lo = max(0, centre_idx - band_strikes)
    hi = min(len(strikes), centre_idx + band_strikes + 1)
    candidates = strikes[lo:hi]

    implied: list[tuple[float, float]] = []
    for k in candidates:
        f_k = _implied_f(by_k[k])
        if f_k is not None:
            implied.append((k, f_k))

    if not implied:
        return SyntheticForwardResult(None, None, None, 0, ())

    f_med = float(median([f for _, f in implied]))
    atm = min(strikes, key=lambda k: abs(k - f_med))
    basis = (f_med - spot) if spot is not None else None
    return SyntheticForwardResult(
        synthetic_f=f_med,
        atm_strike=atm,
        basis=basis,
        n_strikes_used=len(implied),
        per_strike_f=tuple(implied),
    )
