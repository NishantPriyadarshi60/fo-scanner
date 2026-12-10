"""Conventional price–OI buildup labels.

These are positioning *interpretations*, not proof of who initiated the trade.
Directional product logic must NOT treat CE/PE label→bullish/bearish votes as
independent OI confirmation of index direction (see docs/OI_ABLATION_TEST.md).
"""

from __future__ import annotations

from enum import Enum


class BuildupState(str, Enum):
    LONG_BUILDUP = "long_buildup"
    SHORT_BUILDUP = "short_buildup"
    SHORT_COVERING = "short_covering"
    LONG_UNWINDING = "long_unwinding"
    NO_SIGNIFICANT_CHANGE = "no_significant_change"
    UNDEFINED_BASELINE = "undefined_baseline"


def classify_buildup(
    price_t: float | None,
    price_prev: float | None,
    oi_t: float | None,
    oi_prev: float | None,
    *,
    price_pct_threshold: float = 0.5,
    oi_abs_threshold: float = 25.0,
    oi_pct_threshold: float = 0.5,
) -> BuildupState:
    """Classify one fixed contract over one comparison window.

    Price move uses a *percentage* threshold (not fixed rupees), so index options
    at different premium levels are comparable.

    Missing / non-positive previous price (common for untraded strikes reporting 0)
    or missing OI → UNDEFINED_BASELINE (never treat as zero activity).
    Baseline OI <= 0 → UNDEFINED_BASELINE.
    """
    if price_t is None or price_prev is None:
        return BuildupState.UNDEFINED_BASELINE
    if price_prev <= 0 or price_t <= 0:
        return BuildupState.UNDEFINED_BASELINE
    if oi_t is None or oi_prev is None:
        return BuildupState.UNDEFINED_BASELINE
    if oi_prev <= 0:
        return BuildupState.UNDEFINED_BASELINE

    price_pct = ((price_t - price_prev) / price_prev) * 100.0
    d_oi = oi_t - oi_prev
    oi_pct = (d_oi / oi_prev) * 100.0

    # Strict sign checks: a zero change is never "up" or "down", even if a
    # threshold is 0 (otherwise a no-change pair would read as Long Buildup).
    price_up = price_pct > 0 and price_pct >= price_pct_threshold
    price_down = price_pct < 0 and price_pct <= -price_pct_threshold
    oi_up = d_oi > 0 and d_oi >= oi_abs_threshold and oi_pct >= oi_pct_threshold
    oi_down = d_oi < 0 and d_oi <= -oi_abs_threshold and abs(oi_pct) >= oi_pct_threshold

    if price_up and oi_up:
        return BuildupState.LONG_BUILDUP
    if price_down and oi_up:
        return BuildupState.SHORT_BUILDUP
    if price_up and oi_down:
        return BuildupState.SHORT_COVERING
    if price_down and oi_down:
        return BuildupState.LONG_UNWINDING
    return BuildupState.NO_SIGNIFICANT_CHANGE
