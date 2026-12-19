"""Plain row types shared by the Postgres reader and the demo data source."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, Sequence


@dataclass(frozen=True)
class Target:
    underlying: str
    expiry: date
    last_at: datetime | None
    snapshots: int


@dataclass(frozen=True)
class SnapshotRow:
    id: int
    received_at: datetime
    underlying_ltp: float | None
    synthetic_f: float | None
    atm_strike: float | None
    basis: float | None
    spot_stale: bool | None
    pcr_full: float | None
    in_settlement_window: bool | None
    max_pain_strike: float | None
    max_pain_tied: bool


@dataclass(frozen=True)
class LegRow:
    snapshot_id: int
    strike: float
    option_type: str
    last_price: float | None
    bid: float | None
    ask: float | None
    oi: float | None
    iv: float | None
    gamma: float | None = None


@dataclass(frozen=True)
class WallRow:
    side: str
    rank: int
    strike: float
    oi: float | None


class ChainSource(Protocol):
    """Read-only access to recorded chains. Implementations must never write."""

    mode: str

    def targets(self) -> list[Target]: ...

    def session_snapshots(self, underlying: str, expiry: date) -> list[SnapshotRow]:
        """Snapshots of the latest IST trading day for this series, ascending."""
        ...

    def legs(self, snapshot_id: int) -> list[LegRow]: ...

    def atm_legs(self, snapshot_ids: Sequence[int]) -> dict[int, list[LegRow]]:
        """Legs at (or nearest to) each snapshot's ATM anchor strike."""
        ...

    def walls(self, snapshot_id: int) -> list[WallRow]: ...
