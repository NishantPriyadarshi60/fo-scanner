"""Live signal pipeline: GEX profile cache + SignalEngine evaluation + signal persistence.

Used by scripts/run_orderflow.py. Every public method is fail-safe: a Postgres
outage, a missing chain snapshot, or an evaluation error never propagates into
tick / bar / event ingestion.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Callable

from fo_scanner.market_calendar import as_ist, now_ist
from fo_scanner.orderflow.models import OrderflowBar1m, OrderflowEvent
from fo_scanner.orderflow.signal_engine import SignalEngine, TradeIndication

log = logging.getLogger(__name__)

DEFAULT_GEX_REFRESH_SEC = 50.0  # within the requested 45-60 s window


def load_latest_gex_profile(settings: Any = None, underlying: str = "NIFTY", *, source: Any = None) -> Any:
    """Compute the latest dealer GEX profile for the nearest active expiry (read-only).

    Returns a GexProfile, or None when there is no active expiry / snapshot.
    May raise on database errors; callers should use LatestGexCache for fail-safe use.
    """
    from fo_scanner.insights.postgres_source import PostgresChainSource, order_targets_active_first
    from fo_scanner.orderflow.gex_engine import compute_gex_profile

    u = underlying.strip().upper()
    src = source if source is not None else PostgresChainSource(settings)
    today = now_ist().date()
    targets = order_targets_active_first(src.targets(), today=today)
    active = [t for t in targets if t.underlying.upper() == u and t.expiry >= today]
    if not active:
        return None
    exp = active[0].expiry
    snaps = src.session_snapshots(u, exp)
    if not snaps:
        return None
    latest = snaps[-1]
    spot = latest.underlying_ltp or latest.synthetic_f or latest.atm_strike
    if spot is None or spot <= 0:
        return None
    legs = src.legs(latest.id)
    return compute_gex_profile(
        legs,
        spot=float(spot),
        expiry=exp,
        underlying=u,
        as_of=latest.received_at,
        max_pain_strike=latest.max_pain_strike,
    )


class LatestGexCache:
    """Caches the latest GEX profile and refreshes it in a background thread.

    get() never blocks on Postgres: it returns the cached profile immediately and,
    when the cache is older than refresh_sec, starts one background refresh.
    Failures keep the previous profile (or None) and are logged by type only.
    """

    def __init__(
        self,
        loader: Callable[[], Any] | None = None,
        *,
        settings: Any = None,
        underlying: str = "NIFTY",
        refresh_sec: float = DEFAULT_GEX_REFRESH_SEC,
        background: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._loader = loader or (lambda: load_latest_gex_profile(settings, underlying))
        self.refresh_sec = float(refresh_sec)
        self.background = background
        self._clock = clock
        self._lock = threading.Lock()
        self._profile: Any = None
        self._last_attempt: float | None = None
        self._refreshing = False
        self._thread: threading.Thread | None = None
        self.refresh_failures = 0
        self.refreshes = 0

    def _refresh(self) -> None:
        try:
            profile = self._loader()
            with self._lock:
                if profile is not None:
                    self._profile = profile
                self.refreshes += 1
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self.refresh_failures += 1
            log.warning("GEX profile refresh failed (%s); keeping cached profile", type(exc).__name__)
        finally:
            with self._lock:
                self._refreshing = False

    def get(self) -> Any:
        now = self._clock()
        start = False
        with self._lock:
            if not self._refreshing and (self._last_attempt is None or now - self._last_attempt >= self.refresh_sec):
                self._refreshing = True
                self._last_attempt = now
                start = True
        if start:
            if self.background:
                self._thread = threading.Thread(target=self._refresh, name="gex-refresh", daemon=True)
                self._thread.start()
            else:
                self._refresh()
        with self._lock:
            return self._profile

    def wait(self, timeout: float = 10.0) -> None:
        """Wait for an in-flight background refresh (tests / shutdown)."""
        t = self._thread
        if t is not None:
            t.join(timeout)


class OrderflowSignalPipeline:
    """Feeds closed bars + recent events into SignalEngine and persists emitted signals."""

    def __init__(
        self,
        storage: Any,
        gex_provider: Callable[[], Any] | None,
        *,
        signal_engine: SignalEngine | None = None,
        max_events: int = 100,
        event_window_minutes: float = 15.0,
        enabled: bool = True,
    ) -> None:
        self.storage = storage
        self.gex_provider = gex_provider
        self.engine = signal_engine or SignalEngine()
        self.max_events = int(max_events)
        self.event_window = timedelta(minutes=event_window_minutes)
        self.enabled = enabled
        self._events: deque[OrderflowEvent] = deque(maxlen=self.max_events)
        self._cvd_history: deque[tuple[datetime, int]] = deque(maxlen=120)
        self.signals_emitted = 0
        self.signals_saved_db = 0
        self.evaluation_errors = 0
        self.last_signals: list[TradeIndication] = []

    def add_events(self, events: Any) -> None:
        for ev in events or ():
            self._events.append(ev)

    def recent_events(self, now: datetime | None = None) -> list[OrderflowEvent]:
        items = list(self._events)
        if now is None:
            return items
        cutoff = as_ist(now) - self.event_window
        return [e for e in items if as_ist(e.event_ts) >= cutoff]

    def _cvd_slope(self, bar: OrderflowBar1m) -> int | None:
        ts = as_ist(bar.bar_ts)
        past = [c for t, c in self._cvd_history if t <= ts - timedelta(minutes=15)]
        self._cvd_history.append((ts, int(bar.session_cvd)))
        if not past:
            return None
        return int(bar.session_cvd) - int(past[-1])

    def on_bar_closed(self, bar: OrderflowBar1m, events: Any = ()) -> list[TradeIndication]:
        """Record events, then evaluate the closed bar. Never raises."""
        self.add_events(events)
        if not self.enabled or self.gex_provider is None:
            return []
        try:
            gex = self.gex_provider()
        except Exception as exc:  # noqa: BLE001
            self.evaluation_errors += 1
            log.warning("Signal evaluation skipped: GEX provider error (%s)", type(exc).__name__)
            return []
        if gex is None:
            return []
        try:
            slope = self._cvd_slope(bar)
            sigs = self.engine.evaluate(
                gex=gex,
                bar=bar,
                recent_events=self.recent_events(bar.bar_ts),
                cvd_slope=slope,
            )
        except Exception as exc:  # noqa: BLE001
            self.evaluation_errors += 1
            log.warning("Signal evaluation failed (%s)", type(exc).__name__)
            return []
        saved: list[TradeIndication] = []
        for sig in sigs:
            self.signals_emitted += 1
            try:
                if self.storage.save_signal(sig):
                    self.signals_saved_db += 1
            except Exception as exc:  # noqa: BLE001
                self.evaluation_errors += 1
                log.warning("Saving signal failed (%s)", type(exc).__name__)
            saved.append(sig)
            log.info(
                "Signal %s %s tier %s at %s (entry %.2f)",
                sig.setup_type, sig.direction, sig.tier, sig.ts.isoformat(), sig.entry_ref,
            )
        self.last_signals = saved
        return saved
