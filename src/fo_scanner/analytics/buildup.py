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
    price_t: float,
    price_prev: float,
    oi_t: float | None,
    oi_prev: float | None,
    *,
    price_threshold: float,
    oi_abs_threshold: float,
    oi_pct_threshold: float = 0.5,
) -> BuildupState:
    """Classify one fixed contract over one comparison window.

    OI missing → UNDEFINED_BASELINE (never treat as zero).
    Baseline OI == 0 with new OI → UNDEFINED_BASELINE for % purposes
    (newly active); absolute rise alone is not auto-labelled here.
    """
    if oi_t is None or oi_prev is None:
        return BuildupState.UNDEFINED_BASELINE
    if oi_prev <= 0:
        return BuildupState.UNDEFINED_BASELINE

    d_price = price_t - price_prev
    d_oi = oi_t - oi_prev
    oi_pct = (d_oi / oi_prev) * 100.0

    price_up = d_price >= price_threshold
    price_down = d_price <= -price_threshold
    oi_up = d_oi >= oi_abs_threshold and oi_pct >= oi_pct_threshold
    oi_down = d_oi <= -oi_abs_threshold and abs(oi_pct) >= oi_pct_threshold

    if price_up and oi_up:
        return BuildupState.LONG_BUILDUP
    if price_down and oi_up:
        return BuildupState.SHORT_BUILDUP
    if price_up and oi_down:
        return BuildupState.SHORT_COVERING
    if price_down and oi_down:
        return BuildupState.LONG_UNWINDING
    return BuildupState.NO_SIGNIFICANT_CHANGE
