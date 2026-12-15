"""Comparison windows (15m / 30m / 60m / 2h / session) over recorded snapshots.

Pure helpers: callers pass snapshot timestamps; nothing here touches the DB.
The "session" window starts at the first snapshot of the same IST trading day
as the latest snapshot. Fixed windows look back from the latest snapshot and
fall back to the earliest same-day snapshot when history is shorter (partial).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Sequence

from fo_scanner.market_calendar import as_ist

WINDOW_MINUTES: dict[str, int | None] = {
    "15m": 15,
    "30m": 30,
    "60m": 60,
    "2h": 120,
    "session": None,
}
WINDOWS: tuple[str, ...] = tuple(WINDOW_MINUTES)


class UnknownWindowError(ValueError):
    """Raised for a window key outside WINDOWS."""


def parse_window(window: str) -> str:
    key = (window or "").strip().lower()
    if key in {"1h"}:
        key = "60m"
    if key in {"120m"}:
        key = "2h"
    if key not in WINDOW_MINUTES:
        raise UnknownWindowError(
            f"Unknown window {window!r}; expected one of {', '.join(WINDOWS)}"
        )
    return key


def ist_trading_day(when: datetime) -> date:
    return as_ist(when).date()


@dataclass(frozen=True)
class WindowResolution:
    window: str
    requested_minutes: int | None
    latest_index: int
    reference_index: int
    latest_at: datetime
    reference_at: datetime
    target_at: datetime | None
    elapsed_minutes: float
    partial: bool
    note: str

    def as_dict(self) -> dict:
        return {
            "window": self.window,
            "requested_minutes": self.requested_minutes,
            "latest_at": as_ist(self.latest_at).isoformat(),
            "reference_at": as_ist(self.reference_at).isoformat(),
            "target_at": as_ist(self.target_at).isoformat() if self.target_at else None,
            "elapsed_minutes": round(self.elapsed_minutes, 2),
            "partial": self.partial,
            "note": self.note,
        }


def resolve_window(times: Sequence[datetime], window: str) -> WindowResolution | None:
    """Pick the reference snapshot for `window`.

    `times` must be the received_at values of one (underlying, expiry) series in
    ascending order (timezone-aware). Only snapshots from the same IST trading
    day as the latest one are eligible. Returns None when `times` is empty.
    """
    key = parse_window(window)
    if not times:
        return None
    latest_index = len(times) - 1
    latest_at = times[latest_index]
    day = ist_trading_day(latest_at)
    first_same_day = latest_index
    while first_same_day > 0 and ist_trading_day(times[first_same_day - 1]) == day:
        first_same_day -= 1

    minutes = WINDOW_MINUTES[key]
    target_at: datetime | None = None
    if minutes is None:
        ref_index = first_same_day
        partial = False
        note = "session start (first snapshot of the IST trading day)"
    else:
        target_at = latest_at - timedelta(minutes=minutes)
        ref_index = None
        for i in range(latest_index, first_same_day - 1, -1):
            if times[i] <= target_at:
                ref_index = i
                break
        if ref_index is None:
            ref_index = first_same_day
            partial = True
            note = (
                f"only {(latest_at - times[ref_index]).total_seconds() / 60.0:.1f} min "
                f"of same-day history; using earliest snapshot"
            )
        else:
            partial = False
            note = "reference = last snapshot at or before window start"

    if ref_index == latest_index:
        partial = True
        note = "only one snapshot in session; no comparison possible"

    elapsed = (latest_at - times[ref_index]).total_seconds() / 60.0
    return WindowResolution(
        window=key,
        requested_minutes=minutes,
        latest_index=latest_index,
        reference_index=ref_index,
        latest_at=latest_at,
        reference_at=times[ref_index],
        target_at=target_at,
        elapsed_minutes=elapsed,
        partial=partial,
        note=note,
    )
