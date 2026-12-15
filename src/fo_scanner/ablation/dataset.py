"""Rebuild per-bar strike snapshots from rollingoption bars (contracts keyed by the per-bar strike)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import median
from typing import Sequence

from fo_scanner.market_calendar import as_ist
from fo_scanner.probes.common import minute_floor
from fo_scanner.providers.dhan_history import MinuteBar, RollingOptionBar

STAGE_TAG = {"stage": "A-dev", "price_source": "close", "has_bid_ask": False}


@dataclass(frozen=True)
class LegClose:
    close: float | None
    oi: float | None
    iv: float | None
    volume: float | None
    label: str


@dataclass
class BarSnapshot:
    ts: datetime
    spot: float | None
    legs: dict[tuple[float, str], LegClose] = field(default_factory=dict)
    fut_close: float | None = None
    fut_oi: float | None = None


@dataclass
class RebuildStats:
    option_bars: int = 0
    dropped_no_strike: int = 0
    conflicting_labels: int = 0
    snapshots: int = 0
    days: int = 0
    futures_minutes_matched: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def rebuild_snapshots(
    option_bars: Sequence[RollingOptionBar],
    futures_bars: Sequence[MinuteBar] = (),
) -> tuple[dict[date, list[BarSnapshot]], RebuildStats]:
    """Group bars by minute → {(actual strike, CE/PE): close/oi/iv}.

    A contract is identified by its *per-bar* strike, never by the ATM±N label (the
    label rolls with spot). If two labels report the same strike in one minute, the
    first one is kept and the conflict is counted.
    """
    st = RebuildStats(option_bars=len(option_bars))
    by_min: dict[datetime, BarSnapshot] = {}
    spots: dict[datetime, list[float]] = defaultdict(list)
    for b in option_bars:
        if b.strike is None:
            st.dropped_no_strike += 1
            continue
        m = minute_floor(b.ts)
        snap = by_min.get(m)
        if snap is None:
            snap = by_min[m] = BarSnapshot(ts=m, spot=None)
        key = (float(b.strike), b.option_type)
        if key in snap.legs:
            st.conflicting_labels += 1
            continue
        snap.legs[key] = LegClose(b.close, b.oi, b.iv, b.volume, b.label)
        if b.spot is not None:
            spots[m].append(b.spot)
    for m, snap in by_min.items():
        if spots[m]:
            snap.spot = median(spots[m])
    fut = {minute_floor(f.ts): f for f in futures_bars}
    for m, snap in by_min.items():
        f = fut.get(m)
        if f is not None:
            snap.fut_close, snap.fut_oi = f.close, f.oi
            st.futures_minutes_matched += 1
    days: dict[date, list[BarSnapshot]] = defaultdict(list)
    for m in sorted(by_min):
        days[as_ist(m).date()].append(by_min[m])
    st.snapshots = len(by_min)
    st.days = len(days)
    return dict(days), st
