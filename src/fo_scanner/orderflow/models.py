"""Data models for the live NIFTY Futures orderflow collector."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from typing import Any


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _parse_dt(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


@dataclass(frozen=True)
class FuturesContract:
    """Resolved active futures contract metadata."""

    security_id: str
    symbol: str
    underlying: str = "NIFTY"
    expiry: date | None = None
    lot_size: int = 65
    exchange_segment: str = "NSE_FNO"
    exchange_code: int = 2


@dataclass(frozen=True)
class DepthLevel:
    """Single order-book price level."""

    price: float
    quantity: int
    orders: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"price": self.price, "quantity": self.quantity, "orders": self.orders}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DepthLevel:
        return cls(
            price=float(data["price"]),
            quantity=int(data["quantity"]),
            orders=int(data.get("orders", 0)),
        )


@dataclass(frozen=True)
class DepthSnapshot:
    """20-level (or 5-level) order book snapshot."""

    symbol: str
    security_id: str
    ts: datetime
    bids: tuple[DepthLevel, ...]
    asks: tuple[DepthLevel, ...]
    depth_levels: int = 20
    walls: tuple[dict[str, Any], ...] = ()

    @property
    def best_bid(self) -> float | None:
        for lvl in self.bids:
            if lvl.price > 0 and lvl.quantity > 0:
                return lvl.price
        return None

    @property
    def best_ask(self) -> float | None:
        for lvl in self.asks:
            if lvl.price > 0 and lvl.quantity > 0:
                return lvl.price
        return None

    @property
    def spread(self) -> float | None:
        b, a = self.best_bid, self.best_ask
        if b is None or a is None:
            return None
        return round(a - b, 4)

    @property
    def total_bid_qty(self) -> int:
        return sum(lvl.quantity for lvl in self.bids if lvl.price > 0 and lvl.quantity > 0)

    @property
    def total_ask_qty(self) -> int:
        return sum(lvl.quantity for lvl in self.asks if lvl.price > 0 and lvl.quantity > 0)

    @property
    def imbalance_ratio(self) -> float | None:
        tb, ta = self.total_bid_qty, self.total_ask_qty
        total = tb + ta
        if total <= 0:
            return None
        return round((tb - ta) / total, 4)

    def to_record(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "security_id": self.security_id,
            "snap_ts": _iso(self.ts),
            "depth_levels": self.depth_levels,
            "best_bid": self.best_bid,
            "best_ask": self.best_ask,
            "spread": self.spread,
            "total_bid_qty": self.total_bid_qty,
            "total_ask_qty": self.total_ask_qty,
            "imbalance_ratio": self.imbalance_ratio,
            "bids": [lvl.to_dict() for lvl in self.bids],
            "asks": [lvl.to_dict() for lvl in self.asks],
            "walls": list(self.walls),
        }

    @classmethod
    def from_record(cls, rec: dict[str, Any]) -> DepthSnapshot:
        ts = _parse_dt(rec["snap_ts"])
        assert ts is not None
        return cls(
            symbol=str(rec["symbol"]),
            security_id=str(rec["security_id"]),
            ts=ts,
            bids=tuple(DepthLevel.from_dict(x) for x in rec.get("bids", ())),
            asks=tuple(DepthLevel.from_dict(x) for x in rec.get("asks", ())),
            depth_levels=int(rec.get("depth_levels", 20)),
            walls=tuple(rec.get("walls", ())),
        )


@dataclass(frozen=True)
class FuturesTick:
    """Normalized market-feed tick from DhanHQ Full/Quote/Ticker packet."""

    symbol: str
    security_id: str
    ts: datetime
    ltp: float
    ltq: int = 0
    volume: int = 0
    oi: int | None = None
    best_bid: float | None = None
    best_ask: float | None = None
    total_buy_qty: int = 0
    total_sell_qty: int = 0
    avg_price: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    depth_5: tuple[tuple[DepthLevel, DepthLevel], ...] = ()
    ltt_epoch: int | None = None


@dataclass
class FootprintLevel:
    """Bid/ask volume traded at a single price bucket within a 1-minute bar."""

    price: float
    buy_vol: int = 0
    sell_vol: int = 0
    trades: int = 0

    @property
    def total_vol(self) -> int:
        return self.buy_vol + self.sell_vol

    @property
    def delta(self) -> int:
        return self.buy_vol - self.sell_vol

    def to_dict(self) -> dict[str, Any]:
        return {
            "price": self.price,
            "buy_vol": self.buy_vol,
            "sell_vol": self.sell_vol,
            "delta": self.delta,
            "trades": self.trades,
        }


@dataclass(frozen=True)
class DiagonalImbalance:
    """3:1+ diagonal footprint imbalance at a price bucket."""

    price: float
    side: str  # "BUY" or "SELL"
    aggressive_vol: int
    passive_vol: int
    ratio: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VolumeProfile:
    """Session Volume Profile snapshot (POC, 70% VAH/VAL, top HVNs)."""

    poc: float | None
    vah: float | None
    val: float | None
    total_volume: int
    hvns: tuple[tuple[float, int], ...] = ()
    bucket_size: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "poc": self.poc,
            "vah": self.vah,
            "val": self.val,
            "total_volume": self.total_volume,
            "hvns": [{"price": p, "volume": v} for p, v in self.hvns],
            "bucket_size": self.bucket_size,
        }


@dataclass(frozen=True)
class BuildupSignal:
    """15-minute futures buildup regime + top-40% strength flag."""

    regime: str  # LONG_BUILDUP | SHORT_BUILDUP | SHORT_COVERING | LONG_UNWINDING | NEUTRAL
    dp: float
    doi: int
    is_strong: bool
    dp_threshold: float
    doi_threshold: int
    window_minutes: int = 15
    as_of: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "regime": self.regime,
            "dp": round(self.dp, 4),
            "doi": self.doi,
            "is_strong": self.is_strong,
            "dp_threshold": round(self.dp_threshold, 4),
            "doi_threshold": self.doi_threshold,
            "window_minutes": self.window_minutes,
            "as_of": _iso(self.as_of),
        }


@dataclass(frozen=True)
class OrderflowEvent:
    """Microstructure event (big trade, wall, wall pull, absorption, divergence, strong buildup)."""

    event_uid: str
    symbol: str
    security_id: str
    event_ts: datetime
    event_type: str
    side: str
    price: float | None = None
    qty: int | None = None
    strength: float | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {
            "event_uid": self.event_uid,
            "symbol": self.symbol,
            "security_id": self.security_id,
            "event_ts": _iso(self.event_ts),
            "event_type": self.event_type,
            "side": self.side,
            "price": self.price,
            "qty": self.qty,
            "strength": self.strength,
            "details": dict(self.details),
        }

    @classmethod
    def from_record(cls, rec: dict[str, Any]) -> OrderflowEvent:
        ts = _parse_dt(rec["event_ts"])
        assert ts is not None
        return cls(
            event_uid=str(rec["event_uid"]),
            symbol=str(rec["symbol"]),
            security_id=str(rec["security_id"]),
            event_ts=ts,
            event_type=str(rec["event_type"]),
            side=str(rec["side"]),
            price=None if rec.get("price") is None else float(rec["price"]),
            qty=None if rec.get("qty") is None else int(rec["qty"]),
            strength=None if rec.get("strength") is None else float(rec["strength"]),
            details=dict(rec.get("details") or {}),
        )


@dataclass(frozen=True)
class OrderflowBar1m:
    """Completed 1-minute futures orderflow + footprint bar."""

    symbol: str
    security_id: str
    bar_ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    buy_vol: int
    sell_vol: int
    bar_delta: int
    session_cvd: int
    max_delta: int
    min_delta: int
    oi_open: int | None = None
    oi_close: int | None = None
    oi_delta: int | None = None
    tick_count: int = 0
    poc: float | None = None
    vah: float | None = None
    val: float | None = None
    buildup_regime: str | None = None
    buildup_is_strong: bool = False
    buildup_dp: float | None = None
    buildup_doi: int | None = None
    footprint: dict[str, dict[str, Any]] = field(default_factory=dict)
    imbalances: tuple[dict[str, Any], ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "security_id": self.security_id,
            "bar_ts": _iso(self.bar_ts),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "buy_vol": self.buy_vol,
            "sell_vol": self.sell_vol,
            "bar_delta": self.bar_delta,
            "session_cvd": self.session_cvd,
            "max_delta": self.max_delta,
            "min_delta": self.min_delta,
            "oi_open": self.oi_open,
            "oi_close": self.oi_close,
            "oi_delta": self.oi_delta,
            "tick_count": self.tick_count,
            "poc": self.poc,
            "vah": self.vah,
            "val": self.val,
            "buildup_regime": self.buildup_regime,
            "buildup_is_strong": self.buildup_is_strong,
            "buildup_dp": self.buildup_dp,
            "buildup_doi": self.buildup_doi,
            "footprint": dict(self.footprint),
            "imbalances": list(self.imbalances),
        }

    @classmethod
    def from_record(cls, rec: dict[str, Any]) -> OrderflowBar1m:
        bar_ts = _parse_dt(rec["bar_ts"])
        assert bar_ts is not None
        return cls(
            symbol=str(rec["symbol"]),
            security_id=str(rec["security_id"]),
            bar_ts=bar_ts,
            open=float(rec["open"]),
            high=float(rec["high"]),
            low=float(rec["low"]),
            close=float(rec["close"]),
            volume=int(rec["volume"]),
            buy_vol=int(rec["buy_vol"]),
            sell_vol=int(rec["sell_vol"]),
            bar_delta=int(rec["bar_delta"]),
            session_cvd=int(rec["session_cvd"]),
            max_delta=int(rec["max_delta"]),
            min_delta=int(rec["min_delta"]),
            oi_open=None if rec.get("oi_open") is None else int(rec["oi_open"]),
            oi_close=None if rec.get("oi_close") is None else int(rec["oi_close"]),
            oi_delta=None if rec.get("oi_delta") is None else int(rec["oi_delta"]),
            tick_count=int(rec.get("tick_count", 0)),
            poc=None if rec.get("poc") is None else float(rec["poc"]),
            vah=None if rec.get("vah") is None else float(rec["vah"]),
            val=None if rec.get("val") is None else float(rec["val"]),
            buildup_regime=rec.get("buildup_regime"),
            buildup_is_strong=bool(rec.get("buildup_is_strong", False)),
            buildup_dp=None if rec.get("buildup_dp") is None else float(rec["buildup_dp"]),
            buildup_doi=None if rec.get("buildup_doi") is None else int(rec["buildup_doi"]),
            footprint=dict(rec.get("footprint") or {}),
            imbalances=tuple(rec.get("imbalances") or ()),
        )
