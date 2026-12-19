"""20-Level Depth Liquidity Analyzer: Liquidity Walls, Wall Pulls (Spoofs), and Absorption."""

from __future__ import annotations

import hashlib
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from fo_scanner.orderflow.models import DepthLevel, DepthSnapshot, OrderflowEvent


@dataclass(frozen=True)
class DepthAnalyzerConfig:
    """Thresholds for 20-depth liquidity analysis (NIFTY Futures lot size = 65)."""

    wall_multiplier: float = 3.0
    min_wall_qty: int = 1950  # 30 lots
    wall_pull_drop_pct: float = 0.60
    wall_pull_max_traded_ratio: float = 0.25
    wall_pull_window_sec: float = 15.0
    absorption_min_qty: int = 1300  # 20 lots
    absorption_zone_pts: float = 2.0
    absorption_window_sec: float = 45.0
    absorption_cooldown_sec: float = 30.0
    price_tick_tolerance: float = 0.5


@dataclass
class _TrackedWall:
    side: str  # "BID" or "ASK"
    price: float
    qty: int
    first_seen: datetime
    last_seen: datetime
    ratio: float


@dataclass(frozen=True)
class _TradePrint:
    ts: datetime
    price: float
    qty: int
    side: str  # "BUY" or "SELL"


def _make_uid(prefix: str, symbol: str, ts: datetime, extra: str) -> str:
    raw = f"{prefix}|{symbol}|{ts.isoformat()}|{extra}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


class DepthAnalyzer:
    """Tracks 20-level resting liquidity across consecutive snapshots."""

    def __init__(self, config: DepthAnalyzerConfig | None = None) -> None:
        self.cfg = config or DepthAnalyzerConfig()
        self._tracked_walls: dict[tuple[str, float], _TrackedWall] = {}
        self._trades: deque[_TradePrint] = deque()
        self._prev_snap: DepthSnapshot | None = None
        self._latest_price: float | None = None
        self._last_absorption_ts: dict[str, datetime] = {}

    def reset(self) -> None:
        self._tracked_walls.clear()
        self._trades.clear()
        self._prev_snap = None
        self._latest_price = None
        self._last_absorption_ts.clear()

    def record_trade(self, ts: datetime, price: float, qty: int, side: str) -> None:
        """Feed executed trades so wall-pull vs genuine-fill and absorption can be verified."""
        self._latest_price = price
        if qty <= 0:
            return
        self._trades.append(_TradePrint(ts=ts, price=price, qty=qty, side=side.upper()))
        self._prune_trades(ts)

    def _prune_trades(self, now: datetime) -> None:
        keep_sec = max(self.cfg.absorption_window_sec, self.cfg.wall_pull_window_sec) + 5.0
        cutoff = now - timedelta(seconds=keep_sec)
        while self._trades and self._trades[0].ts < cutoff:
            self._trades.popleft()

    def _traded_volume_near(
        self,
        price: float,
        start_ts: datetime,
        end_ts: datetime,
        *,
        tolerance: float,
        side: str | None = None,
    ) -> int:
        total = 0
        for tr in self._trades:
            if tr.ts <= start_ts or tr.ts > end_ts:
                continue
            if side is not None and tr.side != side:
                continue
            if abs(tr.price - price) <= tolerance:
                total += tr.qty
        return total

    def detect_walls(self, snap: DepthSnapshot) -> list[dict[str, Any]]:
        """Identify resting levels >= wall_multiplier * 20-level median AND >= min_wall_qty."""
        walls: list[dict[str, Any]] = []
        for side_label, levels in (("BID", snap.bids), ("ASK", snap.asks)):
            valid = [lvl for lvl in levels if lvl.price > 0 and lvl.quantity > 0]
            if not valid:
                continue
            med = float(median(lvl.quantity for lvl in valid))
            threshold = max(float(self.cfg.min_wall_qty), med * self.cfg.wall_multiplier)
            for idx, lvl in enumerate(valid):
                if lvl.quantity >= threshold:
                    ratio = round(lvl.quantity / med, 2) if med > 0 else 0.0
                    walls.append(
                        {
                            "side": side_label,
                            "level": idx + 1,
                            "price": lvl.price,
                            "qty": lvl.quantity,
                            "orders": lvl.orders,
                            "median_qty": round(med, 1),
                            "ratio": ratio,
                        }
                    )
        return walls

    def _qty_at_price(self, levels: tuple[DepthLevel, ...], price: float) -> int:
        # Match the specific resting price level (NIFTY Fut tick is 0.05/0.10)
        return sum(
            lvl.quantity
            for lvl in levels
            if lvl.price > 0 and lvl.quantity > 0 and abs(lvl.price - price) <= 0.05 + 1e-6
        )

    def _qty_in_zone(self, levels: tuple[DepthLevel, ...], anchor: float, zone_pts: float) -> int:
        return sum(
            lvl.quantity
            for lvl in levels
            if lvl.price > 0 and lvl.quantity > 0 and abs(lvl.price - anchor) <= zone_pts
        )

    def on_depth(self, snap: DepthSnapshot) -> tuple[DepthSnapshot, list[OrderflowEvent]]:
        """Process a 20-level DepthSnapshot and return (annotated_snapshot, events)."""
        self._prune_trades(snap.ts)
        events: list[OrderflowEvent] = []
        current_walls = self.detect_walls(snap)
        current_wall_keys: set[tuple[str, float]] = set()

        # 1. Check previously tracked walls for Wall Pull / Spoof
        if self._prev_snap is not None:
            elapsed = (snap.ts - self._prev_snap.ts).total_seconds()
            for key, tracked in list(self._tracked_walls.items()):
                side, price = key
                levels = snap.bids if side == "BID" else snap.asks
                new_qty = self._qty_at_price(levels, price)
                vanished = tracked.qty - new_qty
                drop_pct = vanished / tracked.qty if tracked.qty > 0 else 0.0

                if (
                    0.0 <= elapsed <= self.cfg.wall_pull_window_sec
                    and vanished > 0
                    and drop_pct >= self.cfg.wall_pull_drop_pct
                ):
                    traded_qty = self._traded_volume_near(
                        price,
                        self._prev_snap.ts,
                        snap.ts,
                        tolerance=self.cfg.price_tick_tolerance,
                    )
                    traded_ratio = traded_qty / vanished if vanished > 0 else 1.0
                    if traded_ratio < self.cfg.wall_pull_max_traded_ratio:
                        events.append(
                            OrderflowEvent(
                                event_uid=_make_uid(
                                    "wall_pull",
                                    snap.symbol,
                                    snap.ts,
                                    f"{side}:{price:.2f}:{vanished}",
                                ),
                                symbol=snap.symbol,
                                security_id=snap.security_id,
                                event_ts=snap.ts,
                                event_type="WALL_PULL",
                                side=side,
                                price=price,
                                qty=vanished,
                                strength=round(drop_pct, 3),
                                details={
                                    "prev_qty": tracked.qty,
                                    "new_qty": new_qty,
                                    "vanished_qty": vanished,
                                    "drop_pct": round(drop_pct, 4),
                                    "traded_qty": traded_qty,
                                    "traded_ratio": round(traded_ratio, 4),
                                    "elapsed_sec": round(elapsed, 2),
                                },
                            )
                        )
                    del self._tracked_walls[key]
                elif new_qty < self.cfg.min_wall_qty * 0.5:
                    del self._tracked_walls[key]

        # 2. Register new walls
        for w in current_walls:
            key = (w["side"], round(float(w["price"]), 2))
            current_wall_keys.add(key)
            existing = self._tracked_walls.get(key)
            if existing is None:
                self._tracked_walls[key] = _TrackedWall(
                    side=w["side"],
                    price=float(w["price"]),
                    qty=int(w["qty"]),
                    first_seen=snap.ts,
                    last_seen=snap.ts,
                    ratio=float(w["ratio"]),
                )
                events.append(
                    OrderflowEvent(
                        event_uid=_make_uid(
                            "wall",
                            snap.symbol,
                            snap.ts,
                            f"{w['side']}:{w['price']:.2f}:{w['qty']}",
                        ),
                        symbol=snap.symbol,
                        security_id=snap.security_id,
                        event_ts=snap.ts,
                        event_type="LIQUIDITY_WALL",
                        side=w["side"],
                        price=float(w["price"]),
                        qty=int(w["qty"]),
                        strength=float(w["ratio"]),
                        details=dict(w),
                    )
                )
            else:
                existing.qty = int(w["qty"])
                existing.last_seen = snap.ts
                existing.ratio = float(w["ratio"])

        # Drop stale tracked walls not refreshed for > 60s
        for key, tracked in list(self._tracked_walls.items()):
            if key not in current_wall_keys and (snap.ts - tracked.last_seen).total_seconds() > 60.0:
                del self._tracked_walls[key]

        # 3. Absorption Detection (aggressive flow hitting resting zone without price advancing)
        if self._prev_snap is not None:
            events.extend(self._detect_absorption(snap, self._prev_snap))

        annotated = DepthSnapshot(
            symbol=snap.symbol,
            security_id=snap.security_id,
            ts=snap.ts,
            bids=snap.bids,
            asks=snap.asks,
            depth_levels=snap.depth_levels,
            walls=tuple(current_walls),
        )
        self._prev_snap = annotated
        return annotated, events

    def _detect_absorption(
        self, snap: DepthSnapshot, prev_snap: DepthSnapshot
    ) -> list[OrderflowEvent]:
        events: list[OrderflowEvent] = []
        win_start = snap.ts - timedelta(seconds=self.cfg.absorption_window_sec)
        zone = self.cfg.absorption_zone_pts

        # Bullish absorption: aggressive SELLs hammering best_bid zone, price holds, bid liquidity holds/replenishes
        if snap.best_bid is not None:
            last_bull = self._last_absorption_ts.get("BUY")
            cooldown_ok = (
                last_bull is None
                or (snap.ts - last_bull).total_seconds() >= self.cfg.absorption_cooldown_sec
            )
            if cooldown_ok:
                agg_sell = self._traded_volume_near(
                    snap.best_bid, win_start, snap.ts, tolerance=zone, side="SELL"
                )
                price_held = (
                    self._latest_price is None
                    or self._latest_price >= snap.best_bid - self.cfg.price_tick_tolerance
                )
                curr_bid_zone = self._qty_in_zone(snap.bids, snap.best_bid, zone)
                prev_bid_zone = self._qty_in_zone(prev_snap.bids, snap.best_bid, zone)
                liquidity_held = (
                    curr_bid_zone >= self.cfg.min_wall_qty * 0.5
                    and (prev_bid_zone == 0 or curr_bid_zone >= prev_bid_zone * 0.70)
                )
                if agg_sell >= self.cfg.absorption_min_qty and price_held and liquidity_held:
                    self._last_absorption_ts["BUY"] = snap.ts
                    strength = round(agg_sell / self.cfg.absorption_min_qty, 2)
                    events.append(
                        OrderflowEvent(
                            event_uid=_make_uid(
                                "absorb",
                                snap.symbol,
                                snap.ts,
                                f"BUY:{snap.best_bid:.2f}:{agg_sell}",
                            ),
                            symbol=snap.symbol,
                            security_id=snap.security_id,
                            event_ts=snap.ts,
                            event_type="ABSORPTION",
                            side="BUY",
                            price=snap.best_bid,
                            qty=agg_sell,
                            strength=strength,
                            details={
                                "aggressive_side": "SELL",
                                "absorbed_qty": agg_sell,
                                "resting_zone_qty": curr_bid_zone,
                                "prev_resting_zone_qty": prev_bid_zone,
                                "window_sec": self.cfg.absorption_window_sec,
                                "zone_pts": zone,
                            },
                        )
                    )

        # Bearish absorption: aggressive BUYs hammering best_ask zone, price stalls, ask liquidity holds/replenishes
        if snap.best_ask is not None:
            last_bear = self._last_absorption_ts.get("SELL")
            cooldown_ok = (
                last_bear is None
                or (snap.ts - last_bear).total_seconds() >= self.cfg.absorption_cooldown_sec
            )
            if cooldown_ok:
                agg_buy = self._traded_volume_near(
                    snap.best_ask, win_start, snap.ts, tolerance=zone, side="BUY"
                )
                price_held = (
                    self._latest_price is None
                    or self._latest_price <= snap.best_ask + self.cfg.price_tick_tolerance
                )
                curr_ask_zone = self._qty_in_zone(snap.asks, snap.best_ask, zone)
                prev_ask_zone = self._qty_in_zone(prev_snap.asks, snap.best_ask, zone)
                liquidity_held = (
                    curr_ask_zone >= self.cfg.min_wall_qty * 0.5
                    and (prev_ask_zone == 0 or curr_ask_zone >= prev_ask_zone * 0.70)
                )
                if agg_buy >= self.cfg.absorption_min_qty and price_held and liquidity_held:
                    self._last_absorption_ts["SELL"] = snap.ts
                    strength = round(agg_buy / self.cfg.absorption_min_qty, 2)
                    events.append(
                        OrderflowEvent(
                            event_uid=_make_uid(
                                "absorb",
                                snap.symbol,
                                snap.ts,
                                f"SELL:{snap.best_ask:.2f}:{agg_buy}",
                            ),
                            symbol=snap.symbol,
                            security_id=snap.security_id,
                            event_ts=snap.ts,
                            event_type="ABSORPTION",
                            side="SELL",
                            price=snap.best_ask,
                            qty=agg_buy,
                            strength=strength,
                            details={
                                "aggressive_side": "BUY",
                                "absorbed_qty": agg_buy,
                                "resting_zone_qty": curr_ask_zone,
                                "prev_resting_zone_qty": prev_ask_zone,
                                "window_sec": self.cfg.absorption_window_sec,
                                "zone_pts": zone,
                            },
                        )
                    )

        return events
