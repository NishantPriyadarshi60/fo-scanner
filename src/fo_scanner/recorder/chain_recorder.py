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
    holiday_calendar_known,
    holiday_name,
    in_expiry_settlement_window,
    is_nse_fo_holiday,
    market_session_open,
    now_ist,
    select_recordable_expiries,
)
from fo_scanner.providers.dhan_adapter import (
    BANKNIFTY,
    NIFTY,
    DhanAdapter,
    DhanAuthError,
    DhanRateLimitError,
    UnderlyingSpec,
)
from fo_scanner.recorder.fallback import (
    FLUSH_LIMIT,
    OFF_HOURS_FLUSH_LIMIT,
    LocalFallback,
    is_db_unavailable,
)
from fo_scanner.recorder.store import ChainStore

log = logging.getLogger(__name__)

RATE_LIMIT_BACKOFF_SEC = (15.0, 30.0, 60.0, 120.0)
TOKEN_EXPIRED_SLEEP_SEC = 300.0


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
        adapter: DhanAdapter | None = None,
        store: ChainStore | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.adapter = adapter or DhanAdapter(self.settings)
        self.store = store or ChainStore(self.settings)
        self.include_banknifty = include_banknifty
        self.expiries_per_underlying = expiries_per_underlying
        self._targets: list[ChainTarget] = []
        self._targets_resolved_on: date | None = None
        self._rate_limit_hits = 0
        self._unknown_calendar_warned_on: date | None = None
        # Targets that failed (any error) during the current capture_once call.
        self._cycle_failed_targets = 0
        self.fallback = LocalFallback()

    def _insert_snapshot(self, snap) -> int:
        with connect(self.settings) as conn:
            return self.store.insert_snapshot(conn, snap)

    def _snapshot_already_stored(self, snap) -> bool:
        with connect(self.settings) as conn:
            return self.store.snapshot_already_stored(conn, snap)

    def flush_fallback(
        self, *, limit: int = FLUSH_LIMIT, refresh_workbook: bool = True
    ) -> int:
        fallback = getattr(self, "fallback", None)
        if fallback is None or fallback.pending_count() == 0:
            return 0
        try:
            moved = fallback.flush(
                self._insert_snapshot,
                already_stored=self._snapshot_already_stored,
                limit=limit,
                refresh_workbook=refresh_workbook,
            )
        except Exception as exc:
            if is_db_unavailable(exc):
                log.warning("Fallback still queued — database unavailable")
                return 0
            log.exception("Fallback flush failed")
            return 0
        if moved:
            log.info("Transferred %s fallback snapshot(s) into the database", moved)
        return moved

    def _drain_fallback_while_idle(self) -> bool:
        """Flush queued snapshots when live capture is paused.

        Outside market hours the old loop only slept, so a recovered tunnel
        never emptied the local queue until the next session. Returns True when
        there is still work left (caller should keep draining).
        """
        fallback = getattr(self, "fallback", None)
        if fallback is None or fallback.pending_count() == 0:
            return False
        pending_before = fallback.pending_count()
        log.info(
            "Outside live capture — draining %s queued fallback snapshot(s)",
            pending_before,
        )
        # Skip Excel rebuild while draining: re-reading hundreds of full-chain
        # JSON files after every batch is what made overnight flush crawl.
        moved = self.flush_fallback(
            limit=OFF_HOURS_FLUSH_LIMIT, refresh_workbook=False
        )
        remaining = fallback.pending_count()
        if remaining == 0:
            log.info("Fallback queue cleared")
            return False
        if moved == 0:
            # DB still down or every file failed — back off.
            time.sleep(30)
            return True
        # Keep draining without waiting a full minute between batches.
        return True

    def resolve_targets(self) -> list[ChainTarget]:
        underlyings = [NIFTY]
        if self.include_banknifty:
            underlyings.append(BANKNIFTY)
        now = now_ist()
        targets: list[ChainTarget] = []
        for u in underlyings:
            listed = self.adapter.expiry_list(u)
            expiries = select_recordable_expiries(
                listed, limit=self.expiries_per_underlying, now=now
            )
            log.info(
                "Resolved %s active expiries for %s: %s (from %s listed)",
                len(expiries),
                u.key,
                expiries,
                listed,
            )
            for exp in expiries:
                targets.append(ChainTarget(u, exp))
        self._targets = targets
        self._targets_resolved_on = now.date()
        return targets

    def _targets_need_refresh(self, targets: list[ChainTarget]) -> bool:
        today = now_ist().date()
        if self._targets_resolved_on != today:
            return True
        if not targets:
            return True
        # After expiry-day cutoff the front contract is dead — pull the next ones once.
        return any(not expiry_chain_tradable(t.expiry) for t in targets)

    def capture_once(self, targets: list[ChainTarget] | None = None) -> list[int]:
        targets = targets or self.resolve_targets()
        self._cycle_failed_targets = 0
        ids: list[int] = []
        self.flush_fallback()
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
                    "Expiry settlement window 15:00–15:30 for %s %s — still recording",
                    t.underlying.key,
                    t.expiry,
                )
            snap = None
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
            except (DhanRateLimitError, DhanAuthError):
                self._cycle_failed_targets += 1
                raise
            except Exception as exc:
                self._cycle_failed_targets += 1
                if snap is not None and is_db_unavailable(exc):
                    try:
                        self.fallback.queue_snapshot(snap)
                        log.warning(
                            "Database unavailable — kept %s %s snapshot in local Excel fallback",
                            t.underlying.key,
                            t.expiry,
                        )
                        continue
                    except Exception:
                        log.exception("Could not write local fallback snapshot")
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

    def _backoff_rate_limit(self) -> None:
        idx = min(self._rate_limit_hits, len(RATE_LIMIT_BACKOFF_SEC) - 1)
        delay = RATE_LIMIT_BACKOFF_SEC[idx]
        self._rate_limit_hits += 1
        log.warning("Dhan rate limit (RL001); backing off %.0fs", delay)
        time.sleep(delay)

    def run_loop(self, *, cycles: int | None = None) -> None:
        targets: list[ChainTarget] | None = None
        n = 0
        last_token_check = 0.0
        while cycles is None or n < cycles:
            try:
                now = now_ist()
                if self.settings.recorder_respect_market_hours:
                    if is_nse_fo_holiday(now.date()):
                        if self._drain_fallback_while_idle():
                            continue
                        if not holiday_calendar_known(now.year):
                            # Unknown calendar year: fail closed, but warn once per day.
                            if self._unknown_calendar_warned_on != now.date():
                                log.warning(
                                    "No NSE holiday calendar for %s — recording paused; "
                                    "add the list to market_calendar.py",
                                    now.year,
                                )
                                self._unknown_calendar_warned_on = now.date()
                        else:
                            log.warning(
                                "NSE F&O holiday (%s). Sleeping 300s.",
                                holiday_name(now.date()) or now.date().isoformat(),
                            )
                        time.sleep(300)
                        continue
                    if not market_session_open(now):
                        if self._drain_fallback_while_idle():
                            continue
                        log.warning(
                            "Outside F&O session (Mon–Fri 09:15–15:45 IST). Sleeping 60s. "
                            "Pass overnight only if you set recorder_respect_market_hours=false."
                        )
                        time.sleep(60)
                        continue

                if time.monotonic() - last_token_check > 900 or last_token_check == 0.0:
                    token = self.settings.dhan_access_token.get_secret_value()
                    info = warn_if_token_expiring(token)
                    last_token_check = time.monotonic()
                    if info.seconds_remaining is not None and info.seconds_remaining <= 0:
                        log.error(
                            "Dhan access token expired — pausing capture for %.0fs; "
                            "renew .env and restart the recorder",
                            TOKEN_EXPIRED_SLEEP_SEC,
                        )
                        time.sleep(TOKEN_EXPIRED_SLEEP_SEC)
                        continue

                if targets is None or self._targets_need_refresh(targets):
                    log.info("Resolving expiry targets (startup, date rollover or front expired)")
                    targets = self.resolve_targets()
                    if not targets:
                        log.error("No targets after refresh — sleeping 60s")
                        time.sleep(60)
                        continue

                started = time.monotonic()
                ids = self.capture_once(targets)
                # Reset backoff only after a fully clean cycle: something stored and
                # no target failed (rate-limit errors abort the cycle via exception).
                if ids and self._cycle_failed_targets == 0:
                    self._rate_limit_hits = 0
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
            except DhanRateLimitError:
                self._backoff_rate_limit()
            except DhanAuthError:
                log.error(
                    "Dhan rejected the access token — pausing capture for %.0fs",
                    TOKEN_EXPIRED_SLEEP_SEC,
                )
                time.sleep(TOKEN_EXPIRED_SLEEP_SEC)
            except Exception:
                log.exception("Recorder cycle crashed; sleeping 15s then continuing")
                time.sleep(15)
