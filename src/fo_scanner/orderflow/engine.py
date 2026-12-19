"""Orderflow Analytics Engine: Lee-Ready Aggressor, Footprint, Volume Profile, 15m Buildup."""

from __future__ import annotations

import hashlib
import math
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from fo_scanner.market_calendar import as_ist
from fo_scanner.orderflow.depth_analyzer import DepthAnalyzer, DepthAnalyzerConfig
from fo_scanner.orderflow.models import (
    BuildupSignal,
    DepthSnapshot,
    DiagonalImbalance,
    FootprintLevel,
    FuturesTick,
    OrderflowBar1m,
    OrderflowEvent,
    VolumeProfile,
)


@dataclass(frozen=True)
class OrderflowConfig:
    """Configuration for the NIFTY Futures orderflow analytics engine."""

    bucket_size: float = 1.0  # Price bucket width in points (0.5 or 1.0 for NIFTY Fut)
    big_trade_qty: int = 650  # 10 NIFTY lots (10 * 65)
    imbalance_ratio: float = 3.0  # >= 3:1 diagonal imbalance
    imbalance_min_vol: int = 195  # >= 3 NIFTY lots minimum aggressive volume
    value_area_pct: float = 0.70  # 70% Value Area (VAH / VAL)
    hvn_count: int = 5
    buildup_window_minutes: int = 15
    buildup_strong_quantile: float = 0.60  # Top 40% (60th percentile) per empirical research
    buildup_min_samples: int = 15
    buildup_history_size: int = 240
    # Calibrated NIFTY 15m fallback thresholds during session warmup (< buildup_min_samples)
    default_strong_dp: float = 18.0
    default_strong_doi: int = 35_000
    depth_quote_max_age_sec: float = 2.0
    divergence_lookback_bars: int = 5
    divergence_min_vol: int = 1300  # 20 lots


def _uid(prefix: str, symbol: str, ts: datetime, extra: str) -> str:
    raw = f"{prefix}|{symbol}|{ts.isoformat()}|{extra}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _minute_floor_ist(dt: datetime) -> datetime:
    return as_ist(dt).replace(second=0, microsecond=0)


def _bucket_price(price: float, bucket_size: float) -> float:
    if bucket_size <= 0:
        return round(price, 2)
    return round(round(price / bucket_size) * bucket_size, 4)


def _quantile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * q
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)


class SessionVolumeProfile:
    """Incremental per-price-bucket volume histogram computing POC, VAH/VAL, and HVNs."""

    def __init__(self, bucket_size: float = 1.0, value_area_pct: float = 0.70, hvn_count: int = 5) -> None:
        self.bucket_size = bucket_size
        self.value_area_pct = value_area_pct
        self.hvn_count = hvn_count
        self._bins: dict[float, int] = {}
        self._total_volume: int = 0

    def reset(self) -> None:
        self._bins.clear()
        self._total_volume = 0

    def add(self, price: float, qty: int) -> None:
        if qty <= 0:
            return
        b = _bucket_price(price, self.bucket_size)
        self._bins[b] = self._bins.get(b, 0) + qty
        self._total_volume += qty

    def snapshot(self) -> VolumeProfile:
        if not self._bins or self._total_volume <= 0:
            return VolumeProfile(
                poc=None,
                vah=None,
                val=None,
                total_volume=0,
                hvns=(),
                bucket_size=self.bucket_size,
            )

        prices = sorted(self._bins.keys())
        poc_idx = max(range(len(prices)), key=lambda i: (self._bins[prices[i]], -abs(i - len(prices) // 2)))
        poc = prices[poc_idx]

        target_vol = self._total_volume * self.value_area_pct
        cum_vol = self._bins[poc]
        lo = poc_idx
        hi = poc_idx

        while cum_vol < target_vol and (lo > 0 or hi < len(prices) - 1):
            up_vol = self._bins[prices[hi + 1]] if hi + 1 < len(prices) else -1
            dn_vol = self._bins[prices[lo - 1]] if lo - 1 >= 0 else -1
            if up_vol >= dn_vol:
                hi += 1
                cum_vol += self._bins[prices[hi]]
            else:
                lo -= 1
                cum_vol += self._bins[prices[lo]]

        hvns = tuple(
            sorted(self._bins.items(), key=lambda kv: (-kv[1], kv[0]))[: self.hvn_count]
        )
        return VolumeProfile(
            poc=poc,
            vah=prices[hi],
            val=prices[lo],
            total_volume=self._total_volume,
            hvns=hvns,
            bucket_size=self.bucket_size,
        )


class BuildupRegimeTracker:
    """Rolling 15-minute NIFTY Futures buildup classifier with top-40% strength gate."""

    def __init__(self, config: OrderflowConfig) -> None:
        self.cfg = config
        self._bars: deque[OrderflowBar1m] = deque(maxlen=max(60, config.buildup_window_minutes + 5))
        self._abs_dp_hist: deque[float] = deque(maxlen=config.buildup_history_size)
        self._abs_doi_hist: deque[int] = deque(maxlen=config.buildup_history_size)

    def reset(self) -> None:
        self._bars.clear()
        self._abs_dp_hist.clear()
        self._abs_doi_hist.clear()

    def update(self, bar: OrderflowBar1m) -> BuildupSignal | None:
        """Record a closed 1m bar and compute the 15-minute buildup signal if enough bars exist."""
        self._bars.append(bar)
        w = self.cfg.buildup_window_minutes
        if len(self._bars) <= w:
            return None

        ref = self._bars[-1 - w]
        if ref.oi_close is None or bar.oi_close is None:
            return None

        dp = bar.close - ref.close
        doi = bar.oi_close - ref.oi_close

        if dp > 0 and doi > 0:
            regime = "LONG_BUILDUP"
        elif dp < 0 and doi > 0:
            regime = "SHORT_BUILDUP"
        elif dp > 0 and doi < 0:
            regime = "SHORT_COVERING"
        elif dp < 0 and doi < 0:
            regime = "LONG_UNWINDING"
        else:
            regime = "NEUTRAL"

        if len(self._abs_dp_hist) >= self.cfg.buildup_min_samples:
            dp_thr = _quantile(list(self._abs_dp_hist), self.cfg.buildup_strong_quantile)
            doi_thr = int(_quantile([float(x) for x in self._abs_doi_hist], self.cfg.buildup_strong_quantile))
        else:
            dp_thr = self.cfg.default_strong_dp
            doi_thr = self.cfg.default_strong_doi

        is_strong = regime != "NEUTRAL" and abs(dp) >= dp_thr and abs(doi) >= doi_thr

        # Update rolling history after evaluation so current bar is judged against prior distribution
        self._abs_dp_hist.append(abs(dp))
        self._abs_doi_hist.append(abs(doi))

        return BuildupSignal(
            regime=regime,
            dp=round(dp, 4),
            doi=doi,
            is_strong=is_strong,
            dp_threshold=round(dp_thr, 4),
            doi_threshold=doi_thr,
            window_minutes=w,
            as_of=bar.bar_ts,
        )


@dataclass
class _WorkingBar:
    symbol: str
    security_id: str
    bar_ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    buy_vol: int = 0
    sell_vol: int = 0
    bar_delta: int = 0
    max_delta: int = 0
    min_delta: int = 0
    oi_open: int | None = None
    oi_close: int | None = None
    tick_count: int = 0
    footprint: dict[float, FootprintLevel] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.footprint is None:
            self.footprint = {}


class OrderflowEngine:
    """Stateful real-time NIFTY Futures orderflow analytics engine."""

    def __init__(
        self,
        config: OrderflowConfig | None = None,
        depth_config: DepthAnalyzerConfig | None = None,
    ) -> None:
        self.cfg = config or OrderflowConfig()
        self.depth_analyzer = DepthAnalyzer(depth_config)
        self.volume_profile = SessionVolumeProfile(
            bucket_size=self.cfg.bucket_size,
            value_area_pct=self.cfg.value_area_pct,
            hvn_count=self.cfg.hvn_count,
        )
        self.buildup_tracker = BuildupRegimeTracker(self.cfg)

        self._session_date: date | None = None
        self._prev_cum_vol: int | None = None
        self._prev_ltp: float | None = None
        self._last_aggressor: str = "BUY"
        self._session_cvd: int = 0

        self._latest_depth: DepthSnapshot | None = None
        self._working_bar: _WorkingBar | None = None
        self._recent_bars: deque[OrderflowBar1m] = deque(maxlen=30)
        self._last_buildup: BuildupSignal | None = None
        self._last_ltp: float | None = None

    @property
    def session_cvd(self) -> int:
        return self._session_cvd

    @property
    def last_ltp(self) -> float | None:
        return self._last_ltp

    @property
    def last_buildup(self) -> BuildupSignal | None:
        return self._last_buildup

    def reset_session(self, session_date: date | None = None) -> None:
        """Reset intraday accumulators on a new IST trading day."""
        self._session_date = session_date
        self._prev_cum_vol = None
        self._prev_ltp = None
        self._last_aggressor = "BUY"
        self._session_cvd = 0
        self._working_bar = None
        self._recent_bars.clear()
        self._last_buildup = None
        self.volume_profile.reset()
        self.buildup_tracker.reset()
        self.depth_analyzer.reset()

    def _effective_quotes(self, tick: FuturesTick) -> tuple[float | None, float | None]:
        """Prefer fresher 20-depth top-of-book if within max age, else fall back to tick quotes."""
        bid, ask = tick.best_bid, tick.best_ask
        if self._latest_depth is not None:
            age = abs((tick.ts - self._latest_depth.ts).total_seconds())
            if age <= self.cfg.depth_quote_max_age_sec:
                if self._latest_depth.best_bid is not None and self._latest_depth.best_ask is not None:
                    return self._latest_depth.best_bid, self._latest_depth.best_ask
        return bid, ask

    def classify_aggressor(
        self,
        ltp: float,
        best_bid: float | None,
        best_ask: float | None,
    ) -> str:
        """Lee-Ready quote rule with tick-rule fallback at midpoint or missing quotes."""
        if best_bid is not None and best_ask is not None and best_bid > 0 and best_ask > 0:
            if ltp >= best_ask:
                side = "BUY"
            elif ltp <= best_bid:
                side = "SELL"
            else:
                # Midpoint / inside spread -> tick rule
                if self._prev_ltp is not None and ltp > self._prev_ltp:
                    side = "BUY"
                elif self._prev_ltp is not None and ltp < self._prev_ltp:
                    side = "SELL"
                else:
                    side = self._last_aggressor
        else:
            if self._prev_ltp is not None and ltp > self._prev_ltp:
                side = "BUY"
            elif self._prev_ltp is not None and ltp < self._prev_ltp:
                side = "SELL"
            else:
                side = self._last_aggressor

        self._last_aggressor = side
        return side

    def _compute_trade_qty(self, tick: FuturesTick) -> int:
        """Compute incremental trade volume while guarding against duplicate/stale packets."""
        if tick.volume > 0:
            if self._prev_cum_vol is None:
                self._prev_cum_vol = tick.volume
                # First packet of the session/stream: use LTQ if available, else 0 to avoid
                # attributing the entire prior day's cumulative volume to the first tick.
                return max(0, int(tick.ltq))
            if tick.volume > self._prev_cum_vol:
                delta = tick.volume - self._prev_cum_vol
                self._prev_cum_vol = tick.volume
                return delta
            # Duplicate or stale cumulative volume packet -> 0
            return 0
        # Fallback when cumulative volume is absent (e.g. ticker-only feed)
        return max(0, int(tick.ltq))

    def _compute_diagonal_imbalances(
        self, footprint: dict[float, FootprintLevel]
    ) -> tuple[DiagonalImbalance, ...]:
        """Detect >= 3:1 diagonal imbalances across adjacent price buckets."""
        if len(footprint) < 2:
            return ()
        prices = sorted(footprint.keys())
        imbalances: list[DiagonalImbalance] = []
        ratio_thr = self.cfg.imbalance_ratio
        min_vol = self.cfg.imbalance_min_vol

        for i in range(1, len(prices)):
            p_lo = prices[i - 1]
            p_hi = prices[i]
            # Only compare genuinely adjacent buckets (within 1.5x bucket_size)
            if p_hi - p_lo > self.cfg.bucket_size * 1.5 + 1e-6:
                continue
            lo_lvl = footprint[p_lo]
            hi_lvl = footprint[p_hi]

            # Bullish diagonal imbalance: aggressive BUY at p_hi vs aggressive SELL at p_lo
            if hi_lvl.buy_vol >= min_vol:
                passive = lo_lvl.sell_vol
                if passive == 0:
                    imbalances.append(
                        DiagonalImbalance(
                            price=p_hi,
                            side="BUY",
                            aggressive_vol=hi_lvl.buy_vol,
                            passive_vol=0,
                            ratio=float(hi_lvl.buy_vol),
                        )
                    )
                else:
                    ratio = hi_lvl.buy_vol / passive
                    if ratio >= ratio_thr:
                        imbalances.append(
                            DiagonalImbalance(
                                price=p_hi,
                                side="BUY",
                                aggressive_vol=hi_lvl.buy_vol,
                                passive_vol=passive,
                                ratio=round(ratio, 2),
                            )
                        )

            # Bearish diagonal imbalance: aggressive SELL at p_lo vs aggressive BUY at p_hi
            if lo_lvl.sell_vol >= min_vol:
                passive = hi_lvl.buy_vol
                if passive == 0:
                    imbalances.append(
                        DiagonalImbalance(
                            price=p_lo,
                            side="SELL",
                            aggressive_vol=lo_lvl.sell_vol,
                            passive_vol=0,
                            ratio=float(lo_lvl.sell_vol),
                        )
                    )
                else:
                    ratio = lo_lvl.sell_vol / passive
                    if ratio >= ratio_thr:
                        imbalances.append(
                            DiagonalImbalance(
                                price=p_lo,
                                side="SELL",
                                aggressive_vol=lo_lvl.sell_vol,
                                passive_vol=passive,
                                ratio=round(ratio, 2),
                            )
                        )

        return tuple(imbalances)

    def _finalize_working_bar(self) -> tuple[OrderflowBar1m, list[OrderflowEvent]]:
        wb = self._working_bar
        assert wb is not None
        events: list[OrderflowEvent] = []

        vp = self.volume_profile.snapshot()
        imbalances = self._compute_diagonal_imbalances(wb.footprint)
        oi_delta = (
            wb.oi_close - wb.oi_open
            if wb.oi_open is not None and wb.oi_close is not None
            else None
        )
        fp_serialized = {
            f"{price:.2f}": lvl.to_dict()
            for price, lvl in sorted(wb.footprint.items())
        }

        prelim_bar = OrderflowBar1m(
            symbol=wb.symbol,
            security_id=wb.security_id,
            bar_ts=wb.bar_ts,
            open=wb.open,
            high=wb.high,
            low=wb.low,
            close=wb.close,
            volume=wb.volume,
            buy_vol=wb.buy_vol,
            sell_vol=wb.sell_vol,
            bar_delta=wb.bar_delta,
            session_cvd=self._session_cvd,
            max_delta=wb.max_delta,
            min_delta=wb.min_delta,
            oi_open=wb.oi_open,
            oi_close=wb.oi_close,
            oi_delta=oi_delta,
            tick_count=wb.tick_count,
            poc=vp.poc,
            vah=vp.vah,
            val=vp.val,
            footprint=fp_serialized,
            imbalances=tuple(imb.to_dict() for imb in imbalances),
        )

        buildup = self.buildup_tracker.update(prelim_bar)
        self._last_buildup = buildup

        bar = OrderflowBar1m(
            **{
                **prelim_bar.__dict__,
                "buildup_regime": buildup.regime if buildup else None,
                "buildup_is_strong": buildup.is_strong if buildup else False,
                "buildup_dp": buildup.dp if buildup else None,
                "buildup_doi": buildup.doi if buildup else None,
            }
        )

        # Emit STRONG_BUILDUP_15M event
        if buildup is not None and buildup.is_strong:
            side = (
                "BULLISH"
                if buildup.regime in {"LONG_BUILDUP", "SHORT_COVERING"}
                else "BEARISH"
            )
            events.append(
                OrderflowEvent(
                    event_uid=_uid("buildup15m", bar.symbol, bar.bar_ts, buildup.regime),
                    symbol=bar.symbol,
                    security_id=bar.security_id,
                    event_ts=bar.bar_ts,
                    event_type="STRONG_BUILDUP_15M",
                    side=side,
                    price=bar.close,
                    qty=abs(buildup.doi),
                    strength=round(abs(buildup.dp) / max(buildup.dp_threshold, 1e-6), 2),
                    details=buildup.to_dict(),
                )
            )

        # Emit DELTA_DIVERGENCE event if bar makes new local high on negative delta or new local low on positive delta
        if len(self._recent_bars) >= self.cfg.divergence_lookback_bars and bar.volume >= self.cfg.divergence_min_vol:
            lookback = list(self._recent_bars)[-self.cfg.divergence_lookback_bars :]
            prev_high = max(b.high for b in lookback)
            prev_low = min(b.low for b in lookback)
            if bar.high > prev_high and bar.bar_delta < 0:
                events.append(
                    OrderflowEvent(
                        event_uid=_uid("div", bar.symbol, bar.bar_ts, "BEARISH"),
                        symbol=bar.symbol,
                        security_id=bar.security_id,
                        event_ts=bar.bar_ts,
                        event_type="DELTA_DIVERGENCE",
                        side="BEARISH",
                        price=bar.high,
                        qty=abs(bar.bar_delta),
                        strength=round(abs(bar.bar_delta) / max(bar.volume, 1), 3),
                        details={
                            "prev_high": prev_high,
                            "bar_high": bar.high,
                            "bar_delta": bar.bar_delta,
                            "bar_volume": bar.volume,
                        },
                    )
                )
            elif bar.low < prev_low and bar.bar_delta > 0:
                events.append(
                    OrderflowEvent(
                        event_uid=_uid("div", bar.symbol, bar.bar_ts, "BULLISH"),
                        symbol=bar.symbol,
                        security_id=bar.security_id,
                        event_ts=bar.bar_ts,
                        event_type="DELTA_DIVERGENCE",
                        side="BULLISH",
                        price=bar.low,
                        qty=abs(bar.bar_delta),
                        strength=round(abs(bar.bar_delta) / max(bar.volume, 1), 3),
                        details={
                            "prev_low": prev_low,
                            "bar_low": bar.low,
                            "bar_delta": bar.bar_delta,
                            "bar_volume": bar.volume,
                        },
                    )
                )

        self._recent_bars.append(bar)
        self._working_bar = None
        return bar, events

    def on_tick(self, tick: FuturesTick) -> tuple[list[OrderflowBar1m], list[OrderflowEvent]]:
        """Process one market-feed tick; returns (closed_bars, emitted_events)."""
        tick_ist = as_ist(tick.ts)
        tick_day = tick_ist.date()
        closed_bars: list[OrderflowBar1m] = []
        events: list[OrderflowEvent] = []

        # Session rollover check
        if self._session_date is not None and tick_day != self._session_date:
            if self._working_bar is not None:
                bar, bar_events = self._finalize_working_bar()
                closed_bars.append(bar)
                events.extend(bar_events)
            self.reset_session(tick_day)
        elif self._session_date is None:
            self._session_date = tick_day

        bar_ts = _minute_floor_ist(tick_ist)
        if self._working_bar is not None and bar_ts > self._working_bar.bar_ts:
            bar, bar_events = self._finalize_working_bar()
            closed_bars.append(bar)
            events.extend(bar_events)

        if self._working_bar is None:
            self._working_bar = _WorkingBar(
                symbol=tick.symbol,
                security_id=tick.security_id,
                bar_ts=bar_ts,
                open=tick.ltp,
                high=tick.ltp,
                low=tick.ltp,
                close=tick.ltp,
                oi_open=tick.oi,
                oi_close=tick.oi,
            )

        wb = self._working_bar
        wb.high = max(wb.high, tick.ltp)
        wb.low = min(wb.low, tick.ltp)
        wb.close = tick.ltp
        wb.tick_count += 1
        if tick.oi is not None:
            if wb.oi_open is None:
                wb.oi_open = tick.oi
            wb.oi_close = tick.oi

        trade_qty = self._compute_trade_qty(tick)
        bid, ask = self._effective_quotes(tick)
        aggressor = self.classify_aggressor(tick.ltp, bid, ask)
        self._prev_ltp = tick.ltp
        self._last_ltp = tick.ltp

        if trade_qty > 0:
            wb.volume += trade_qty
            if aggressor == "BUY":
                wb.buy_vol += trade_qty
                wb.bar_delta += trade_qty
                self._session_cvd += trade_qty
            else:
                wb.sell_vol += trade_qty
                wb.bar_delta -= trade_qty
                self._session_cvd -= trade_qty

            wb.max_delta = max(wb.max_delta, wb.bar_delta)
            wb.min_delta = min(wb.min_delta, wb.bar_delta)

            bucket = _bucket_price(tick.ltp, self.cfg.bucket_size)
            lvl = wb.footprint.get(bucket)
            if lvl is None:
                lvl = FootprintLevel(price=bucket)
                wb.footprint[bucket] = lvl
            if aggressor == "BUY":
                lvl.buy_vol += trade_qty
            else:
                lvl.sell_vol += trade_qty
            lvl.trades += 1

            self.volume_profile.add(tick.ltp, trade_qty)
            self.depth_analyzer.record_trade(tick_ist, tick.ltp, trade_qty, aggressor)

            if trade_qty >= self.cfg.big_trade_qty:
                events.append(
                    OrderflowEvent(
                        event_uid=_uid(
                            "big_trade",
                            tick.symbol,
                            tick_ist,
                            f"{aggressor}:{tick.ltp:.2f}:{trade_qty}:{tick.volume}",
                        ),
                        symbol=tick.symbol,
                        security_id=tick.security_id,
                        event_ts=tick_ist,
                        event_type="BIG_TRADE",
                        side=aggressor,
                        price=tick.ltp,
                        qty=trade_qty,
                        strength=round(trade_qty / self.cfg.big_trade_qty, 2),
                        details={
                            "best_bid": bid,
                            "best_ask": ask,
                            "cum_vol": tick.volume,
                            "lots": round(trade_qty / 65.0, 2),
                        },
                    )
                )

        return closed_bars, events

    def on_depth(self, snap: DepthSnapshot) -> tuple[DepthSnapshot, list[OrderflowEvent]]:
        """Process a 20-level DepthSnapshot through the liquidity analyzer."""
        annotated, events = self.depth_analyzer.on_depth(snap)
        self._latest_depth = annotated
        return annotated, events

    def flush(self) -> tuple[OrderflowBar1m | None, list[OrderflowEvent]]:
        """Finalize and return the currently open 1-minute bar (e.g. on shutdown or replay end)."""
        if self._working_bar is None:
            return None, []
        return self._finalize_working_bar()

    def current_profile(self) -> VolumeProfile:
        return self.volume_profile.snapshot()
