"""Unified GEX + Orderflow Signal Engine (verified empirical edges only).

Emits transparent, rule-based TradeIndications gated by:
  - Spot vs Zero-Gamma Flip regime (ABOVE_FLIP = fade/pin, BELOW_FLIP = momentum)
  - Gamma Walls + OI Walls proximity
  - Verified orderflow confirmations (Absorption, Strong 15m Buildup, Long Unwinding
    contrarian bounce at Put Wall, Wall Pull traps, Delta Divergence, Big Trades)
  - Explicit noise suppression (never fires on unfiltered 5m/15m buildup, standalone
    Zero-Gamma Flip crosses, or standalone delta-PCR)
  - Per-(setup_type, direction) 15-minute cooldown
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from fo_scanner.market_calendar import as_ist
from fo_scanner.orderflow.gex_engine import GexProfile
from fo_scanner.orderflow.models import OrderflowBar1m, OrderflowEvent


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _make_signal_uid(symbol: str, ts: datetime, setup_type: str, direction: str) -> str:
    raw = f"{symbol}|{ts.isoformat()}|{setup_type}|{direction}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


@dataclass(frozen=True)
class SignalEngineConfig:
    wall_proximity_pts: float = 30.0
    opposing_wall_block_pts: float = 25.0
    cooldown_minutes: int = 15
    default_stop_pts: float = 35.0
    default_target_pts: float = 65.0
    wall_pull_delta_min: int = 195  # 3 NIFTY lots
    recent_event_window_sec: float = 180.0


@dataclass(frozen=True)
class TradeIndication:
    signal_uid: str
    symbol: str
    ts: datetime
    direction: str  # "LONG" | "SHORT"
    setup_type: str
    tier: str  # "A" | "B"
    entry_ref: float
    invalidation_level: float | None
    target_level: float | None
    gex_regime: str
    spot: float
    zero_gamma_flip: float | None
    net_gex_cr: float
    reasons: tuple[str, ...] = ()
    context: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {
            "signal_uid": self.signal_uid,
            "symbol": self.symbol,
            "signal_ts": _iso(self.ts),
            "direction": self.direction,
            "setup_type": self.setup_type,
            "tier": self.tier,
            "entry_ref": round(self.entry_ref, 2),
            "invalidation_level": (
                None if self.invalidation_level is None else round(self.invalidation_level, 2)
            ),
            "target_level": None if self.target_level is None else round(self.target_level, 2),
            "gex_regime": self.gex_regime,
            "spot": round(self.spot, 2),
            "zero_gamma_flip": (
                None if self.zero_gamma_flip is None else round(self.zero_gamma_flip, 2)
            ),
            "net_gex_cr": round(self.net_gex_cr, 2),
            "reasons": list(self.reasons),
            "context": dict(self.context),
        }

    @classmethod
    def from_record(cls, rec: dict[str, Any]) -> TradeIndication:
        ts_val = rec["signal_ts"]
        ts = ts_val if isinstance(ts_val, datetime) else datetime.fromisoformat(ts_val)
        return cls(
            signal_uid=str(rec["signal_uid"]),
            symbol=str(rec["symbol"]),
            ts=ts,
            direction=str(rec["direction"]),
            setup_type=str(rec["setup_type"]),
            tier=str(rec["tier"]),
            entry_ref=float(rec["entry_ref"]),
            invalidation_level=(
                None if rec.get("invalidation_level") is None else float(rec["invalidation_level"])
            ),
            target_level=None if rec.get("target_level") is None else float(rec["target_level"]),
            gex_regime=str(rec["gex_regime"]),
            spot=float(rec.get("spot") or rec["entry_ref"]),
            zero_gamma_flip=(
                None if rec.get("zero_gamma_flip") is None else float(rec["zero_gamma_flip"])
            ),
            net_gex_cr=float(rec.get("net_gex_cr") or 0.0),
            reasons=tuple(rec.get("reasons") or ()),
            context=dict(rec.get("context") or {}),
        )


class SignalEngine:
    """Evaluates live GEX structure + NIFTY Futures orderflow into actionable trade indications."""

    def __init__(self, config: SignalEngineConfig | None = None) -> None:
        self.cfg = config or SignalEngineConfig()
        self._last_fired: dict[tuple[str, str], datetime] = {}

    def reset(self) -> None:
        self._last_fired.clear()

    def _cooldown_ok(self, setup_type: str, direction: str, now: datetime) -> bool:
        key = (setup_type, direction)
        prev = self._last_fired.get(key)
        if prev is None:
            return True
        return (now - prev) >= timedelta(minutes=self.cfg.cooldown_minutes)

    def _mark_fired(self, setup_type: str, direction: str, now: datetime) -> None:
        self._last_fired[(setup_type, direction)] = now

    def _recent_events(
        self, events: Sequence[OrderflowEvent], now: datetime
    ) -> list[OrderflowEvent]:
        cutoff = now - timedelta(seconds=self.cfg.recent_event_window_sec)
        return [ev for ev in events if as_ist(ev.event_ts) >= cutoff]

    def _near_wall(self, price: float, *walls: float | None) -> tuple[bool, float | None, float | None]:
        best_wall: float | None = None
        best_dist: float | None = None
        for w in walls:
            if w is None:
                continue
            d = abs(price - w)
            if d <= self.cfg.wall_proximity_pts and (best_dist is None or d < best_dist):
                best_wall = w
                best_dist = d
        return (best_wall is not None, best_wall, best_dist)

    def evaluate(
        self,
        *,
        gex: GexProfile,
        bar: OrderflowBar1m | None,
        recent_events: Sequence[OrderflowEvent] = (),
        cvd_slope: int | None = None,
    ) -> list[TradeIndication]:
        """Evaluate current GEX + latest 1m orderflow bar + recent events.

        Returns 0 or more newly triggered TradeIndications respecting cooldowns and noise filters.
        """
        if bar is None:
            return []

        now = as_ist(bar.bar_ts)
        price = bar.close
        spot = gex.spot
        # Check proximity against both spot and futures close (basis can be 10-30 pts)
        ref_px = spot if abs(spot - price) <= 120 else price
        events = self._recent_events(recent_events, now)
        out: list[TradeIndication] = []

        # Helper event flags
        bull_absorb = [e for e in events if e.event_type == "ABSORPTION" and e.side == "BUY"]
        bear_absorb = [e for e in events if e.event_type == "ABSORPTION" and e.side == "SELL"]
        bull_div = [e for e in events if e.event_type == "DELTA_DIVERGENCE" and e.side == "BULLISH"]
        bear_div = [e for e in events if e.event_type == "DELTA_DIVERGENCE" and e.side == "BEARISH"]
        bull_big = [e for e in events if e.event_type == "BIG_TRADE" and e.side == "BUY"]
        bear_big = [e for e in events if e.event_type == "BIG_TRADE" and e.side == "SELL"]
        ask_pulls = [e for e in events if e.event_type == "WALL_PULL" and e.side == "ASK"]
        bid_pulls = [e for e in events if e.event_type == "WALL_PULL" and e.side == "BID"]

        # ------------------------------------------------------------------ 1. PUT_WALL_ABSORPTION_BOUNCE (LONG)
        near_put, put_wall, put_dist = self._near_wall(ref_px, gex.put_gamma_wall, gex.put_oi_wall)
        if not near_put:
            near_put, put_wall, put_dist = self._near_wall(price, gex.put_gamma_wall, gex.put_oi_wall)

        if near_put and put_wall is not None:
            confirmations: list[str] = []
            if bull_absorb:
                confirmations.append(f"Bullish 20-depth absorption ({bull_absorb[-1].qty} qty at {bull_absorb[-1].price})")
            if bar.buildup_regime == "LONG_UNWINDING":
                confirmations.append("15m Long Unwinding contrarian bounce zone")
            if bar.bar_delta > 0:
                confirmations.append(f"Positive 1m bar delta (+{bar.bar_delta})")
            if bull_div:
                confirmations.append("Bullish delta divergence at local low")
            if bull_big:
                confirmations.append(f"Bullish big trade print ({bull_big[-1].qty} qty)")

            if confirmations and self._cooldown_ok("PUT_WALL_ABSORPTION_BOUNCE", "LONG", now):
                tier = (
                    "A"
                    if (
                        gex.gex_regime == "ABOVE_FLIP"
                        or (bool(bull_absorb) and bar.buildup_regime == "LONG_UNWINDING")
                    )
                    else "B"
                )
                reasons = [
                    f"Price within {put_dist:.1f} pts of Put Wall ({put_wall:.0f})",
                    f"GEX Regime: {gex.gex_regime} (Net GEX {gex.net_gex_cr:+.1f} Cr)",
                    *confirmations,
                ]
                invalidation = round(put_wall - self.cfg.default_stop_pts, 2)
                target = (
                    round(gex.call_gamma_wall, 2)
                    if gex.call_gamma_wall is not None and gex.call_gamma_wall > price + 20
                    else round(price + self.cfg.default_target_pts, 2)
                )
                self._mark_fired("PUT_WALL_ABSORPTION_BOUNCE", "LONG", now)
                out.append(
                    TradeIndication(
                        signal_uid=_make_signal_uid(bar.symbol, now, "PUT_WALL_ABSORPTION_BOUNCE", "LONG"),
                        symbol=bar.symbol,
                        ts=now,
                        direction="LONG",
                        setup_type="PUT_WALL_ABSORPTION_BOUNCE",
                        tier=tier,
                        entry_ref=price,
                        invalidation_level=invalidation,
                        target_level=target,
                        gex_regime=gex.gex_regime,
                        spot=spot,
                        zero_gamma_flip=gex.zero_gamma_flip,
                        net_gex_cr=gex.net_gex_cr,
                        reasons=tuple(reasons),
                        context={
                            "wall_strike": put_wall,
                            "bar_delta": bar.bar_delta,
                            "session_cvd": bar.session_cvd,
                            "buildup_regime": bar.buildup_regime,
                        },
                    )
                )

        # ------------------------------------------------------------------ 2. CALL_WALL_ABSORPTION_REJECTION (SHORT)
        near_call, call_wall, call_dist = self._near_wall(ref_px, gex.call_gamma_wall, gex.call_oi_wall)
        if not near_call:
            near_call, call_wall, call_dist = self._near_wall(price, gex.call_gamma_wall, gex.call_oi_wall)

        if near_call and call_wall is not None:
            confirmations = []
            if bear_absorb:
                confirmations.append(f"Bearish 20-depth absorption ({bear_absorb[-1].qty} qty at {bear_absorb[-1].price})")
            if bar.bar_delta < 0:
                confirmations.append(f"Negative 1m bar delta ({bar.bar_delta})")
            if bear_div:
                confirmations.append("Bearish delta divergence at local high")
            if bear_big:
                confirmations.append(f"Bearish big trade print ({bear_big[-1].qty} qty)")

            if confirmations and self._cooldown_ok("CALL_WALL_ABSORPTION_REJECTION", "SHORT", now):
                tier = "A" if (gex.gex_regime == "ABOVE_FLIP" and bool(bear_absorb)) else "B"
                reasons = [
                    f"Price within {call_dist:.1f} pts of Call Wall ({call_wall:.0f})",
                    f"GEX Regime: {gex.gex_regime} (Net GEX {gex.net_gex_cr:+.1f} Cr)",
                    *confirmations,
                ]
                invalidation = round(call_wall + self.cfg.default_stop_pts, 2)
                target = (
                    round(gex.put_gamma_wall, 2)
                    if gex.put_gamma_wall is not None and gex.put_gamma_wall < price - 20
                    else round(price - self.cfg.default_target_pts, 2)
                )
                self._mark_fired("CALL_WALL_ABSORPTION_REJECTION", "SHORT", now)
                out.append(
                    TradeIndication(
                        signal_uid=_make_signal_uid(bar.symbol, now, "CALL_WALL_ABSORPTION_REJECTION", "SHORT"),
                        symbol=bar.symbol,
                        ts=now,
                        direction="SHORT",
                        setup_type="CALL_WALL_ABSORPTION_REJECTION",
                        tier=tier,
                        entry_ref=price,
                        invalidation_level=invalidation,
                        target_level=target,
                        gex_regime=gex.gex_regime,
                        spot=spot,
                        zero_gamma_flip=gex.zero_gamma_flip,
                        net_gex_cr=gex.net_gex_cr,
                        reasons=tuple(reasons),
                        context={
                            "wall_strike": call_wall,
                            "bar_delta": bar.bar_delta,
                            "session_cvd": bar.session_cvd,
                            "buildup_regime": bar.buildup_regime,
                        },
                    )
                )

        # ------------------------------------------------------------------ 3. NEG_GEX_STRONG_BUILDUP_MOMENTUM
        neg_gex_gate = gex.gex_regime == "BELOW_FLIP" or gex.net_gex_cr < 0
        strong_buildup_ev = any(e.event_type == "STRONG_BUILDUP_15M" for e in events)
        if neg_gex_gate and (bar.buildup_is_strong or strong_buildup_ev) and bar.buildup_regime in {
            "LONG_BUILDUP",
            "SHORT_BUILDUP",
        }:
            direction = "LONG" if bar.buildup_regime == "LONG_BUILDUP" else "SHORT"
            delta_aligned = (
                (direction == "LONG" and (bar.bar_delta > 0 or (cvd_slope is not None and cvd_slope > 0)))
                or (direction == "SHORT" and (bar.bar_delta < 0 or (cvd_slope is not None and cvd_slope < 0)))
            )
            if delta_aligned and self._cooldown_ok("NEG_GEX_STRONG_BUILDUP_MOMENTUM", direction, now):
                # Check if immediately blocked by an opposing Gamma/OI Wall within 25 pts
                opposing_walls = (
                    [gex.call_gamma_wall, gex.call_oi_wall]
                    if direction == "LONG"
                    else [gex.put_gamma_wall, gex.put_oi_wall]
                )
                blocked = any(
                    w is not None
                    and (
                        (direction == "LONG" and 0 <= (w - ref_px) <= self.cfg.opposing_wall_block_pts)
                        or (direction == "SHORT" and 0 <= (ref_px - w) <= self.cfg.opposing_wall_block_pts)
                    )
                    for w in opposing_walls
                )
                tier = "A" if (gex.gex_regime == "BELOW_FLIP" and not blocked) else "B"
                reasons = [
                    f"Negative GEX momentum regime ({gex.gex_regime}, Net GEX {gex.net_gex_cr:+.1f} Cr)",
                    f"Strong 15m {bar.buildup_regime} (dP={bar.buildup_dp}, dOI={bar.buildup_doi})",
                    f"Orderflow aligned (bar_delta={bar.bar_delta:+d}, CVD={bar.session_cvd:+d})",
                ]
                if blocked:
                    reasons.append("Downgraded to Tier B: opposing Gamma/OI wall within 25 pts")
                invalidation = (
                    round(price - self.cfg.default_stop_pts, 2)
                    if direction == "LONG"
                    else round(price + self.cfg.default_stop_pts, 2)
                )
                target = (
                    round(price + self.cfg.default_target_pts, 2)
                    if direction == "LONG"
                    else round(price - self.cfg.default_target_pts, 2)
                )
                self._mark_fired("NEG_GEX_STRONG_BUILDUP_MOMENTUM", direction, now)
                out.append(
                    TradeIndication(
                        signal_uid=_make_signal_uid(bar.symbol, now, "NEG_GEX_STRONG_BUILDUP_MOMENTUM", direction),
                        symbol=bar.symbol,
                        ts=now,
                        direction=direction,
                        setup_type="NEG_GEX_STRONG_BUILDUP_MOMENTUM",
                        tier=tier,
                        entry_ref=price,
                        invalidation_level=invalidation,
                        target_level=target,
                        gex_regime=gex.gex_regime,
                        spot=spot,
                        zero_gamma_flip=gex.zero_gamma_flip,
                        net_gex_cr=gex.net_gex_cr,
                        reasons=tuple(reasons),
                        context={
                            "buildup_regime": bar.buildup_regime,
                            "buildup_dp": bar.buildup_dp,
                            "buildup_doi": bar.buildup_doi,
                            "bar_delta": bar.bar_delta,
                            "opposing_wall_nearby": blocked,
                        },
                    )
                )

        # ------------------------------------------------------------------ 4. WALL_PULL_TRAP (LONG or SHORT)
        if ask_pulls and bar.bar_delta >= self.cfg.wall_pull_delta_min:
            pull = ask_pulls[-1]
            near_any_call, w_strike, _ = self._near_wall(
                pull.price or ref_px, gex.call_gamma_wall, gex.call_oi_wall
            )
            if near_any_call and self._cooldown_ok("WALL_PULL_TRAP", "LONG", now):
                tier = "A" if gex.gex_regime == "BELOW_FLIP" else "B"
                self._mark_fired("WALL_PULL_TRAP", "LONG", now)
                out.append(
                    TradeIndication(
                        signal_uid=_make_signal_uid(bar.symbol, now, "WALL_PULL_TRAP", "LONG"),
                        symbol=bar.symbol,
                        ts=now,
                        direction="LONG",
                        setup_type="WALL_PULL_TRAP",
                        tier=tier,
                        entry_ref=price,
                        invalidation_level=round(price - self.cfg.default_stop_pts, 2),
                        target_level=round(price + self.cfg.default_target_pts, 2),
                        gex_regime=gex.gex_regime,
                        spot=spot,
                        zero_gamma_flip=gex.zero_gamma_flip,
                        net_gex_cr=gex.net_gex_cr,
                        reasons=(
                            f"ASK wall spoof-pulled ({pull.qty} qty at {pull.price}) near Call Wall {w_strike:.0f}",
                            f"Immediate bullish delta burst (+{bar.bar_delta})",
                            f"GEX Regime: {gex.gex_regime}",
                        ),
                        context={"pull_price": pull.price, "pull_qty": pull.qty, "wall_strike": w_strike},
                    )
                )

        if bid_pulls and bar.bar_delta <= -self.cfg.wall_pull_delta_min:
            pull = bid_pulls[-1]
            near_any_put, w_strike, _ = self._near_wall(
                pull.price or ref_px, gex.put_gamma_wall, gex.put_oi_wall
            )
            if near_any_put and self._cooldown_ok("WALL_PULL_TRAP", "SHORT", now):
                tier = "A" if gex.gex_regime == "BELOW_FLIP" else "B"
                self._mark_fired("WALL_PULL_TRAP", "SHORT", now)
                out.append(
                    TradeIndication(
                        signal_uid=_make_signal_uid(bar.symbol, now, "WALL_PULL_TRAP", "SHORT"),
                        symbol=bar.symbol,
                        ts=now,
                        direction="SHORT",
                        setup_type="WALL_PULL_TRAP",
                        tier=tier,
                        entry_ref=price,
                        invalidation_level=round(price + self.cfg.default_stop_pts, 2),
                        target_level=round(price - self.cfg.default_target_pts, 2),
                        gex_regime=gex.gex_regime,
                        spot=spot,
                        zero_gamma_flip=gex.zero_gamma_flip,
                        net_gex_cr=gex.net_gex_cr,
                        reasons=(
                            f"BID wall spoof-pulled ({pull.qty} qty at {pull.price}) near Put Wall {w_strike:.0f}",
                            f"Immediate bearish delta burst ({bar.bar_delta})",
                            f"GEX Regime: {gex.gex_regime}",
                        ),
                        context={"pull_price": pull.price, "pull_qty": pull.qty, "wall_strike": w_strike},
                    )
                )

        return out
