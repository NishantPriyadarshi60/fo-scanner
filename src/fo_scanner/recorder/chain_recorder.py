"""Scheduled option-chain recorder. Nifty-first; no direction engine here."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date

from fo_scanner.auth_token import warn_if_token_expiring
from fo_scanner.config import Settings, get_settings
from fo_scanner.db import connect
from fo_scanner.market_calendar import (
    expiry_chain_tradable,
    holiday_name,
    in_expiry_settlement_window,
    is_nse_fo_holiday,
    market_session_open,
    now_ist,
)
from fo_scanner.providers.dhan_adapter import (
    BANKNIFTY,
    NIFTY,
    DhanAdapter,
    UnderlyingSpec,
)
from fo_scanner.recorder.store import ChainStore

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChainTarget:
    underlying: UnderlyingSpec
    expiry: date


class ChainRecorder:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        include_banknifty: bool = False,
        expiries_per_underlying: int = 2,
    ) -> None:
        self.settings = settings or get_settings()
        self.adapter = DhanAdapter(self.settings)
        self.store = ChainStore(self.settings)
        self.include_banknifty = include_banknifty
        self.expiries_per_underlying = expiries_per_underlying
        self._targets: list[ChainTarget] = []
        self._targets_resolved_on: date | None = None

    def resolve_targets(self) -> list[ChainTarget]:
        underlyings = [NIFTY]
        if self.include_banknifty:
            underlyings.append(BANKNIFTY)
        targets: list[ChainTarget] = []
        for u in underlyings:
            expiries = self.adapter.expiry_list(u)[: self.expiries_per_underlying]
            log.info("Resolved %s expiries for %s: %s", len(expiries), u.key, expiries)
            for exp in expiries:
                targets.append(ChainTarget(u, exp))
        self._targets = targets
        self._targets_resolved_on = now_ist().date()
        return targets

    def _targets_need_refresh(self, targets: list[ChainTarget]) -> bool:
        today = now_ist().date()
        if self._targets_resolved_on != today:
            return True
        if not targets:
            return True
        # After expiry-day cutoff the front contract is dead — pull the next one.
        return any(not expiry_chain_tradable(t.expiry) for t in targets)

    def capture_once(self, targets: list[ChainTarget] | None = None) -> list[int]:
        targets = targets or self.resolve_targets()
        ids: list[int] = []
        now = now_ist()
        for t in targets:
            if not expiry_chain_tradable(t.expiry, now):
                log.info(
                    "Skip %s %s — past expiry-day 15:30 IST cutoff",
                    t.underlying.key,
                    t.expiry,
                )
                continue
            if in_expiry_settlement_window(t.expiry, now):
                log.info(
                    "Expiry settlement window 15:00–15:30 for %s %s — still recording, flag in research",
                    t.underlying.key,
                    t.expiry,
                )
            try:
                # Fetch outside any DB transaction so HTTP latency cannot hold locks.
                snap = self.adapter.option_chain(t.underlying, t.expiry)
                with connect(self.settings) as conn:
                    sid = self.store.insert_snapshot(conn, snap)
                ids.append(sid)
                log.info(
                    "Stored %s %s snapshot_id=%s legs=%s ltp=%s",
                    t.underlying.key,
                    t.expiry,
                    sid,
                    len(snap.legs),
                    snap.underlying_ltp,
                )
            except Exception as exc:
                log.exception(
                    "Failed %s %s: %s", t.underlying.key, t.expiry, type(exc).__name__
                )
                try:
                    with connect(self.settings) as conn:
                        self.store.insert_raw_event(
                            conn,
                            event_type="option_chain_error",
                            payload={"error_type": type(exc).__name__},
                            underlying=t.underlying.key,
                            expiry=t.expiry.isoformat(),
                            http_status=None,
                            error=str(exc)[:500],
                        )
                except Exception:
                    log.exception("Also failed to persist error event")
        return ids

    def run_loop(self, *, cycles: int | None = None) -> None:
        targets = self.resolve_targets()
        if not targets:
            raise RuntimeError("No chain targets resolved — check token / Data API entitlement")
        n = 0
        last_token_check = 0.0
        while cycles is None or n < cycles:
            try:
                now = now_ist()
                if self.settings.recorder_respect_market_hours:
                    if is_nse_fo_holiday(now.date()):
                        log.warning(
                            "NSE F&O holiday (%s). Sleeping 300s.",
                            holiday_name(now.date()) or now.date().isoformat(),
                        )
                        time.sleep(300)
                        continue
                    if not market_session_open(now):
                        log.warning(
                            "Outside F&O session (Mon–Fri 09:15–15:45 IST). Sleeping 60s. "
                            "Pass overnight only if you set recorder_respect_market_hours=false."
                        )
                        time.sleep(60)
                        continue

                # Re-check JWT ~every 15 minutes (and on first cycle).
                if time.monotonic() - last_token_check > 900:
                    warn_if_token_expiring(
                        self.settings.dhan_access_token.get_secret_value()
                    )
                    last_token_check = time.monotonic()

                if self._targets_need_refresh(targets):
                    log.info("Refreshing expiry targets (date rollover or front expired)")
                    targets = self.resolve_targets()
                    if not targets:
                        log.error("No targets after refresh — sleeping 60s")
                        time.sleep(60)
                        continue

                started = time.monotonic()
                self.capture_once(targets)
                n += 1
                elapsed = time.monotonic() - started
                sleep_for = max(0.0, self.settings.chain_cycle_target_sec - elapsed)
                log.info(
                    "Cycle %s done in %.1fs; sleeping %.1fs (min spacing %.1fs)",
                    n,
                    elapsed,
                    sleep_for,
                    self.settings.chain_min_interval_sec,
                )
                if cycles is not None and n >= cycles:
                    break
                time.sleep(sleep_for)
            except Exception:
                log.exception("Recorder cycle crashed; sleeping 15s then continuing")
                time.sleep(15)
