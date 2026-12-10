"""Full-chain max pain: settlement minimizing combined intrinsic payout.

Missing OI is skipped and counted — never coerced to zero.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OptionOiRow:
    strike: float
    call_oi: float | None
    put_oi: float | None


@dataclass(frozen=True)
class MaxPainResult:
    max_pain_strike: float | None
    min_payout: float | None
    tied_strikes: tuple[float, ...]
    payout_curve: tuple[tuple[float, float], ...]
    coverage_strikes: int
    missing_oi_legs: int


def _intrinsic_payout(
    settlement: float,
    rows: list[OptionOiRow],
    multiplier: float,
) -> tuple[float, int]:
    total = 0.0
    missing = 0
    for row in rows:
        if row.call_oi is None:
            missing += 1
        else:
            total += row.call_oi * max(settlement - row.strike, 0.0) * multiplier
        if row.put_oi is None:
            missing += 1
        else:
            total += row.put_oi * max(row.strike - settlement, 0.0) * multiplier
    return total, missing


def compute_max_pain(
    rows: list[OptionOiRow],
    *,
    multiplier: float = 1.0,
    candidate_strikes: list[float] | None = None,
) -> MaxPainResult:
    """Brute-force max pain over candidate settlements (default: listed strikes)."""
    if not rows:
        return MaxPainResult(
            max_pain_strike=None,
            min_payout=None,
            tied_strikes=(),
            payout_curve=(),
            coverage_strikes=0,
            missing_oi_legs=0,
        )

    candidates = candidate_strikes or sorted({r.strike for r in rows})
    curve: list[tuple[float, float]] = []
    missing_at_best = 0
    best_payout: float | None = None
    tied: list[float] = []

    for x in candidates:
        payout, missing = _intrinsic_payout(x, rows, multiplier)
        curve.append((x, payout))
        if best_payout is None or payout < best_payout:
            best_payout = payout
            tied = [x]
            missing_at_best = missing
        elif payout == best_payout:
            tied.append(x)

    # Flat minimum: do not invent a unique target — report all ties.
    max_pain = tied[0] if len(tied) == 1 else None
    return MaxPainResult(
        max_pain_strike=max_pain,
        min_payout=best_payout,
        tied_strikes=tuple(tied),
        payout_curve=tuple(curve),
        coverage_strikes=len(rows),
        missing_oi_legs=missing_at_best,
    )
