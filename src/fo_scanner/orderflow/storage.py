"""Postgres storage + local JSONL fallback queue for live orderflow data."""

from __future__ import annotations

import json
import logging
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import text

from fo_scanner.config import ROOT, Settings
from fo_scanner.db import connect
from fo_scanner.orderflow.models import DepthSnapshot, OrderflowBar1m, OrderflowEvent
from fo_scanner.orderflow.signal_engine import TradeIndication
from fo_scanner.recorder.fallback import is_db_unavailable

log = logging.getLogger(__name__)

DEFAULT_FALLBACK_PATH = ROOT / "data" / "orderflow_fallback.jsonl"
DEFAULT_STATUS_PATH = ROOT / "data" / "orderflow_status.json"

ConnectFactory = Callable[[Settings | None], AbstractContextManager[Any]]


def write_health_status(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write periodic collector health status JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


class OrderflowStorage:
    """Writes orderflow bars, events, 20-depth snapshots, and trade signals to Postgres with JSONL fallback."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        schema: str | None = None,
        fallback_path: Path | None = None,
        dry_run: bool = False,
        connect_fn: ConnectFactory | None = None,
    ) -> None:
        self._settings = settings
        self.schema = schema or (settings.db_schema if settings is not None else "test")
        self.fallback_path = fallback_path or DEFAULT_FALLBACK_PATH
        self.dry_run = dry_run
        self._connect_fn = connect_fn or connect

        self.bars_written = 0
        self.events_written = 0
        self.depth_written = 0
        self.signals_written = 0

    def pending_fallback_count(self) -> int:
        if not self.fallback_path.exists():
            return 0
        with self.fallback_path.open("r", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())

    def _queue_record(self, kind: str, record: dict[str, Any]) -> None:
        self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"kind": kind, "payload": record}
        with self.fallback_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")

    def _insert_bar_record(self, conn: Any, rec: dict[str, Any]) -> None:
        sql = text(
            f"""
            INSERT INTO {self.schema}.orderflow_bars_1m (
                symbol, security_id, bar_ts,
                open, high, low, close, volume,
                buy_vol, sell_vol, bar_delta, session_cvd, max_delta, min_delta,
                oi_open, oi_close, oi_delta, tick_count,
                poc, vah, val,
                buildup_regime, buildup_is_strong, buildup_dp, buildup_doi,
                footprint, imbalances
            ) VALUES (
                :symbol, :security_id, :bar_ts,
                :open, :high, :low, :close, :volume,
                :buy_vol, :sell_vol, :bar_delta, :session_cvd, :max_delta, :min_delta,
                :oi_open, :oi_close, :oi_delta, :tick_count,
                :poc, :vah, :val,
                :buildup_regime, :buildup_is_strong, :buildup_dp, :buildup_doi,
                CAST(:footprint AS jsonb), CAST(:imbalances AS jsonb)
            )
            ON CONFLICT (symbol, bar_ts) DO NOTHING
            """
        )
        params = dict(rec)
        params["footprint"] = json.dumps(rec.get("footprint") or {})
        params["imbalances"] = json.dumps(rec.get("imbalances") or [])
        conn.execute(sql, params)

    def _insert_event_record(self, conn: Any, rec: dict[str, Any]) -> None:
        sql = text(
            f"""
            INSERT INTO {self.schema}.orderflow_events (
                event_uid, symbol, security_id, event_ts,
                event_type, side, price, qty, strength, details
            ) VALUES (
                :event_uid, :symbol, :security_id, :event_ts,
                :event_type, :side, :price, :qty, :strength, CAST(:details AS jsonb)
            )
            ON CONFLICT (event_uid) DO NOTHING
            """
        )
        params = dict(rec)
        params["details"] = json.dumps(rec.get("details") or {})
        conn.execute(sql, params)

    def _insert_depth_record(self, conn: Any, rec: dict[str, Any]) -> None:
        sql = text(
            f"""
            INSERT INTO {self.schema}.orderflow_depth_snapshots (
                symbol, security_id, snap_ts, depth_levels,
                best_bid, best_ask, spread,
                total_bid_qty, total_ask_qty, imbalance_ratio,
                bids, asks, walls
            ) VALUES (
                :symbol, :security_id, :snap_ts, :depth_levels,
                :best_bid, :best_ask, :spread,
                :total_bid_qty, :total_ask_qty, :imbalance_ratio,
                CAST(:bids AS jsonb), CAST(:asks AS jsonb), CAST(:walls AS jsonb)
            )
            ON CONFLICT (symbol, snap_ts) DO NOTHING
            """
        )
        params = dict(rec)
        params["bids"] = json.dumps(rec.get("bids") or [])
        params["asks"] = json.dumps(rec.get("asks") or [])
        params["walls"] = json.dumps(rec.get("walls") or [])
        conn.execute(sql, params)

    def _insert_signal_record(self, conn: Any, rec: dict[str, Any]) -> None:
        sql = text(
            f"""
            INSERT INTO {self.schema}.orderflow_signals (
                signal_uid, symbol, signal_ts, direction, setup_type, tier,
                entry_ref, invalidation_level, target_level,
                gex_regime, spot, zero_gamma_flip, net_gex_cr,
                reasons, context
            ) VALUES (
                :signal_uid, :symbol, :signal_ts, :direction, :setup_type, :tier,
                :entry_ref, :invalidation_level, :target_level,
                :gex_regime, :spot, :zero_gamma_flip, :net_gex_cr,
                CAST(:reasons AS jsonb), CAST(:context AS jsonb)
            )
            ON CONFLICT (signal_uid) DO NOTHING
            """
        )
        params = dict(rec)
        params["reasons"] = json.dumps(rec.get("reasons") or [])
        params["context"] = json.dumps(rec.get("context") or {})
        conn.execute(sql, params)

    def _dispatch_insert(self, conn: Any, kind: str, rec: dict[str, Any]) -> None:
        if kind == "bar":
            self._insert_bar_record(conn, rec)
        elif kind == "event":
            self._insert_event_record(conn, rec)
        elif kind == "depth":
            self._insert_depth_record(conn, rec)
        elif kind == "signal":
            self._insert_signal_record(conn, rec)
        else:
            raise ValueError(f"Unknown orderflow record kind: {kind!r}")

    def _save(self, kind: str, rec: dict[str, Any]) -> bool:
        """Return True if written to Postgres, False if queued to local fallback."""
        if self.dry_run:
            self._queue_record(kind, rec)
            return False

        if self.fallback_path.exists():
            self.flush_fallback()

        try:
            with self._connect_fn(self._settings) as conn:
                self._dispatch_insert(conn, kind, rec)
            return True
        except Exception as exc:
            if is_db_unavailable(exc):
                log.warning("Postgres unavailable (%s); queueing %s to %s", exc, kind, self.fallback_path)
                self._queue_record(kind, rec)
                return False
            raise

    def save_bar(self, bar: OrderflowBar1m) -> bool:
        written = self._save("bar", bar.to_record())
        if written:
            self.bars_written += 1
        return written

    def save_event(self, event: OrderflowEvent) -> bool:
        written = self._save("event", event.to_record())
        if written:
            self.events_written += 1
        return written

    def save_depth_snapshot(self, snap: DepthSnapshot) -> bool:
        written = self._save("depth", snap.to_record())
        if written:
            self.depth_written += 1
        return written

    def save_signal(self, signal: TradeIndication) -> bool:
        written = self._save("signal", signal.to_record())
        if written:
            self.signals_written += 1
        return written

    def flush_fallback(self) -> int:
        """Replay queued local JSONL records into Postgres. Preserves un-flushed rows on failure."""
        if self.dry_run or not self.fallback_path.exists():
            return 0

        lines = [ln for ln in self.fallback_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines:
            self.fallback_path.unlink(missing_ok=True)
            return 0

        flushed = 0
        remaining: list[str] = []

        for idx, line in enumerate(lines):
            try:
                entry = json.loads(line)
                kind = entry["kind"]
                rec = entry["payload"]
            except Exception:
                log.exception("Skipping corrupt fallback line %d", idx)
                continue

            try:
                with self._connect_fn(self._settings) as conn:
                    self._dispatch_insert(conn, kind, rec)
                flushed += 1
                if kind == "bar":
                    self.bars_written += 1
                elif kind == "event":
                    self.events_written += 1
                elif kind == "depth":
                    self.depth_written += 1
                elif kind == "signal":
                    self.signals_written += 1
            except Exception as exc:
                if is_db_unavailable(exc):
                    log.warning("DB unavailable during fallback flush after %d rows: %s", flushed, exc)
                    remaining = lines[idx:]
                    break
                raise

        if remaining:
            tmp = self.fallback_path.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(remaining) + "\n", encoding="utf-8")
            tmp.replace(self.fallback_path)
        else:
            self.fallback_path.unlink(missing_ok=True)

        if flushed:
            log.info("Flushed %d queued orderflow records from %s", flushed, self.fallback_path)
        return flushed
