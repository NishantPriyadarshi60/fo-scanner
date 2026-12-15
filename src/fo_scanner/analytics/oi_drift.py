"""Max-pain drift over a window (descriptive; no direction or confidence)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from fo_scanner.market_calendar import as_ist


@dataclass(frozen=True)
class MaxPainPoint:
    received_at: datetime
    max_pain_strike: float | None
    tied: bool
    underlying_ltp: float | None
    synthetic_f: float | None


def summarize_max_pain_drift(points: Sequence[MaxPainPoint]) -> dict:
    """Series + summary: start/current/drift/min/max/shift count.

    Points with no unique max pain (tie or missing) are kept in the series as
    null and excluded from the summary; they are counted separately.
    """
    series = [
        {
            "received_at": as_ist(p.received_at).isoformat(),
            "max_pain_strike": p.max_pain_strike,
            "tied": p.tied,
            "underlying_ltp": p.underlying_ltp,
            "synthetic_f": p.synthetic_f,
        }
        for p in points
    ]
    valid = [p.max_pain_strike for p in points if p.max_pain_strike is not None]
    tied = sum(1 for p in points if p.max_pain_strike is None and p.tied)
    missing = sum(1 for p in points if p.max_pain_strike is None and not p.tied)
    if not valid:
        summary = {
            "start": None,
            "current": None,
            "drift": None,
            "min": None,
            "max": None,
            "shift_count": 0,
            "points": len(points),
            "tied_points": tied,
            "missing_points": missing,
            "direction": "n/a",
        }
        return {"series": series, "summary": summary}
    shifts = sum(1 for a, b in zip(valid, valid[1:]) if a != b)
    drift = valid[-1] - valid[0]
    summary = {
        "start": valid[0],
        "current": valid[-1],
        "drift": drift,
        "min": min(valid),
        "max": max(valid),
        "shift_count": shifts,
        "points": len(points),
        "tied_points": tied,
        "missing_points": missing,
        "direction": "up" if drift > 0 else ("down" if drift < 0 else "flat"),
    }
    return {"series": series, "summary": summary}
