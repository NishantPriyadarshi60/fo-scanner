"""Per-strike CE/PE buildup between a reference and the latest snapshot.

Uses the conventional price–OI labels from `classify_buildup` (descriptive
positioning, not direction). Strike counts per state are reported in total and
split by CE / PE.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from fo_scanner.analytics.buildup import BuildupState, classify_buildup


@dataclass(frozen=True)
class LegPoint:
    """Minimal per-leg inputs for buildup: one strike/side at one snapshot."""

    strike: float
    option_type: str  # CE | PE
    price: float | None
    oi: float | None


@dataclass(frozen=True)
class StrikeBuildupRow:
    strike: float
    side: str
    price_prev: float | None
    price_now: float | None
    price_delta: float | None
    price_pct: float | None
    oi_prev: float | None
    oi_now: float | None
    oi_delta: float | None
    oi_pct: float | None
    state: BuildupState

    def as_dict(self) -> dict:
        return {
            "strike": self.strike,
            "side": self.side,
            "price_prev": self.price_prev,
            "price_now": self.price_now,
            "price_delta": _r(self.price_delta),
            "price_pct": _r(self.price_pct),
            "oi_prev": self.oi_prev,
            "oi_now": self.oi_now,
            "oi_delta": self.oi_delta,
            "oi_pct": _r(self.oi_pct),
            "state": self.state.value,
        }


def _r(value: float | None, nd: int = 4) -> float | None:
    return None if value is None else round(value, nd)


STATE_KEYS: tuple[str, ...] = tuple(s.value for s in BuildupState)


def empty_counts() -> dict[str, dict[str, int]]:
    return {side: {k: 0 for k in STATE_KEYS} for side in ("total", "CE", "PE")}


@dataclass(frozen=True)
class StrikeBuildupResult:
    rows: tuple[StrikeBuildupRow, ...]
    counts: dict[str, dict[str, int]]

    def as_dict(self) -> dict:
        return {
            "rows": [r.as_dict() for r in self.rows],
            "counts": self.counts,
        }


def _index(legs: Iterable[LegPoint]) -> dict[tuple[float, str], LegPoint]:
    out: dict[tuple[float, str], LegPoint] = {}
    for leg in legs:
        out[(float(leg.strike), leg.option_type)] = leg
    return out


def compute_strike_buildup(
    reference: Iterable[LegPoint],
    current: Iterable[LegPoint],
    *,
    thresholds: Mapping[str, float] | None = None,
) -> StrikeBuildupResult:
    """Classify each strike/side present in the *current* snapshot.

    Legs missing from the reference (newly listed strikes) are reported as
    UNDEFINED_BASELINE. Thresholds are passed straight to `classify_buildup`.
    """
    kwargs = dict(thresholds or {})
    ref = _index(reference)
    cur = _index(current)
    rows: list[StrikeBuildupRow] = []
    counts = empty_counts()
    for key in sorted(cur, key=lambda k: (k[0], k[1])):
        strike, side = key
        now = cur[key]
        prev = ref.get(key)
        p0 = prev.price if prev else None
        o0 = prev.oi if prev else None
        p1, o1 = now.price, now.oi
        state = classify_buildup(p1, p0, o1, o0, **kwargs)
        price_delta = (p1 - p0) if (p1 is not None and p0 is not None) else None
        price_pct = (
            (price_delta / p0 * 100.0) if (price_delta is not None and p0) else None
        )
        oi_delta = (o1 - o0) if (o1 is not None and o0 is not None) else None
        oi_pct = (oi_delta / o0 * 100.0) if (oi_delta is not None and o0) else None
        rows.append(
            StrikeBuildupRow(
                strike=strike,
                side=side,
                price_prev=p0,
                price_now=p1,
                price_delta=price_delta,
                price_pct=price_pct,
                oi_prev=o0,
                oi_now=o1,
                oi_delta=oi_delta,
                oi_pct=oi_pct,
                state=state,
            )
        )
        counts["total"][state.value] += 1
        if side in counts:
            counts[side][state.value] += 1
    return StrikeBuildupResult(rows=tuple(rows), counts=counts)


def band_strikes(strikes: Iterable[float], center: float | None, n: int) -> set[float]:
    """Strikes within ±n listed steps of the strike nearest `center`."""
    ordered = sorted({float(s) for s in strikes})
    if not ordered:
        return set()
    if center is None or n < 0:
        return set(ordered)
    idx = min(range(len(ordered)), key=lambda i: abs(ordered[i] - center))
    lo = max(0, idx - n)
    hi = min(len(ordered), idx + n + 1)
    return set(ordered[lo:hi])
