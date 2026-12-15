"""Shared helpers for the history probes."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Iterable, Sequence

from fo_scanner.market_calendar import IST, as_ist

SESSION_OPEN = time(9, 15)
SESSION_LAST_BAR = time(15, 29)  # 1-min bars 09:15..15:29 → 375 per day


def minute_floor(dt: datetime) -> datetime:
    d = as_ist(dt)
    return d.replace(second=0, microsecond=0)


def session_minutes(day: date, interval: int = 1) -> list[datetime]:
    t = datetime.combine(day, SESSION_OPEN, tzinfo=IST)
    end = datetime.combine(day, SESSION_LAST_BAR, tzinfo=IST)
    out = []
    while t <= end:
        out.append(t)
        t += timedelta(minutes=interval)
    return out


def in_session(dt: datetime) -> bool:
    t = as_ist(dt).time()
    return SESSION_OPEN <= t <= SESSION_LAST_BAR


def stickiness(values: Sequence[float | None]) -> dict:
    """Share of consecutive (both non-null) pairs with zero change."""
    pairs = [(a, b) for a, b in zip(values, values[1:]) if a is not None and b is not None]
    if not pairs:
        return {"pairs": 0, "zero_change_pct": None, "median_bars_between_changes": None}
    zero = sum(1 for a, b in pairs if a == b)
    gaps, run = [], 0
    for a, b in pairs:
        run += 1
        if a != b:
            gaps.append(run)
            run = 0
    return {
        "pairs": len(pairs),
        "zero_change_pct": round(100.0 * zero / len(pairs), 2),
        "median_bars_between_changes": median(gaps) if gaps else None,
    }


def field_stats(values: Iterable[float | None]) -> dict:
    vals = list(values)
    n = len(vals)
    present = [v for v in vals if v is not None]
    nonzero = [v for v in present if v != 0]
    return {
        "n": n,
        "non_null_pct": round(100.0 * len(present) / n, 2) if n else None,
        "non_zero_pct": round(100.0 * len(nonzero) / n, 2) if n else None,
        "min": min(present) if present else None,
        "max": max(present) if present else None,
    }
