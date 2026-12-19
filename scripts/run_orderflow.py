"""Run the live NIFTY Futures Orderflow Collector (Full Market Feed + 20-Depth).

Usage:
  python scripts/run_orderflow.py --synthetic-demo --dry-run
  python scripts/run_orderflow.py --replay /workspace/gex_research/nifty_fut_1m.csv --max-bars 60 --dry-run
  python scripts/run_orderflow.py --security-id 53001 --symbol NIFTY-Dec2026-FUT
  python scripts/run_orderflow.py --scrip-master data/dhan_scrip_master.csv --with-tunnel
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.config import get_settings
from fo_scanner.db import ensure_schema
from fo_scanner.market_calendar import now_ist
from fo_scanner.orderflow.contract_resolver import resolve_front_month_nifty_futures
from fo_scanner.orderflow.dhan_stream import (
    DhanOrderflowStreamer,
    ReplayFeedAdapter,
    SyntheticDemoFeed,
)
from fo_scanner.orderflow.engine import OrderflowConfig, OrderflowEngine
from fo_scanner.orderflow.models import DepthSnapshot, FuturesContract, FuturesTick
from fo_scanner.orderflow.signal_pipeline import LatestGexCache, OrderflowSignalPipeline
from fo_scanner.orderflow.storage import (
    DEFAULT_FALLBACK_PATH,
    DEFAULT_STATUS_PATH,
    OrderflowStorage,
    write_health_status,
)

log = logging.getLogger(__name__)


def _build_status(
    *,
    mode: str,
    contract: FuturesContract,
    engine: OrderflowEngine,
    storage: OrderflowStorage,
    started_mono: float,
    ticks_processed: int,
    depth_processed: int,
    bars_closed: int,
    events_emitted: int,
    event_counts: Counter[str],
    market_feed_connected: bool,
    depth_feed_connected: bool,
    signals_emitted: int = 0,
) -> dict[str, Any]:
    elapsed = max(0.001, time.monotonic() - started_mono)
    vp = engine.current_profile()
    buildup = engine.last_buildup
    return {
        "updated_at_ist": now_ist().isoformat(),
        "mode": mode,
        "symbol": contract.symbol,
        "security_id": contract.security_id,
        "lot_size": contract.lot_size,
        "market_feed_connected": market_feed_connected,
        "depth_feed_connected": depth_feed_connected,
        "uptime_sec": round(elapsed, 2),
        "ticks_processed": ticks_processed,
        "ticks_per_sec": round(ticks_processed / elapsed, 2),
        "depth_updates_processed": depth_processed,
        "depth_updates_per_sec": round(depth_processed / elapsed, 2),
        "bars_closed": bars_closed,
        "bars_written_db": storage.bars_written,
        "events_emitted": events_emitted,
        "events_written_db": storage.events_written,
        "signals_emitted": signals_emitted,
        "signals_written_db": storage.signals_written,
        "event_breakdown": dict(event_counts),
        "fallback_queue_depth": storage.pending_fallback_count(),
        "last_ltp": engine.last_ltp,
        "session_cvd": engine.session_cvd,
        "poc": vp.poc,
        "vah": vp.vah,
        "val": vp.val,
        "buildup_regime": buildup.regime if buildup else None,
        "buildup_is_strong": buildup.is_strong if buildup else False,
        "buildup_dp": buildup.dp if buildup else None,
        "buildup_doi": buildup.doi if buildup else None,
    }


def run_offline_feed(
    *,
    mode: str,
    feed_items: Any,
    contract: FuturesContract,
    engine: OrderflowEngine,
    storage: OrderflowStorage,
    status_path: Path,
    depth_sample_every: int = 10,
) -> dict[str, Any]:
    started = time.monotonic()
    ticks_processed = 0
    depth_processed = 0
    bars_closed = 0
    events_emitted = 0
    event_counts: Counter[str] = Counter()

    for item in feed_items:
        if isinstance(item, DepthSnapshot):
            annotated, events = engine.on_depth(item)
            depth_processed += 1
            if depth_processed % depth_sample_every == 0 or annotated.walls:
                storage.save_depth_snapshot(annotated)
            for ev in events:
                storage.save_event(ev)
                events_emitted += 1
                event_counts[ev.event_type] += 1
        elif isinstance(item, FuturesTick):
            closed_bars, events = engine.on_tick(item)
            ticks_processed += 1
            for bar in closed_bars:
                storage.save_bar(bar)
                bars_closed += 1
            for ev in events:
                storage.save_event(ev)
                events_emitted += 1
                event_counts[ev.event_type] += 1

    final_bar, final_events = engine.flush()
    if final_bar is not None:
        storage.save_bar(final_bar)
        bars_closed += 1
    for ev in final_events:
        storage.save_event(ev)
        events_emitted += 1
        event_counts[ev.event_type] += 1

    status = _build_status(
        mode=mode,
        contract=contract,
        engine=engine,
        storage=storage,
        started_mono=started,
        ticks_processed=ticks_processed,
        depth_processed=depth_processed,
        bars_closed=bars_closed,
        events_emitted=events_emitted,
        event_counts=event_counts,
        market_feed_connected=False,
        depth_feed_connected=False,
    )
    write_health_status(status_path, status)
    return status


def grade_signals_safely(reason: str) -> None:
    """Grade pending signals; never let grading failures stop the collector."""
    try:
        from fo_scanner.orderflow.outcome_grader import grade_pending_signals

        res = grade_pending_signals()
        if res["examined"]:
            log.info("Signal grading (%s): examined=%d updated=%d", reason, res["examined"], res["updated"])
    except Exception as exc:  # noqa: BLE001
        log.warning("Signal grading (%s) skipped: %s", reason, type(exc).__name__)


def _start_periodic_grading(interval_sec: float = 300.0):
    import threading

    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval_sec):
            grade_signals_safely("periodic")

    t = threading.Thread(target=loop, name="signal-grading", daemon=True)
    t.start()
    return stop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live NIFTY Futures Orderflow Collector")
    parser.add_argument("--security-id", type=str, default=None, help="Explicit Dhan security_id override")
    parser.add_argument("--symbol", type=str, default=None, help="Explicit trading symbol override")
    parser.add_argument("--scrip-master", type=str, default=None, help="Path to local Dhan scrip-master CSV")
    parser.add_argument("--download-scrip-master", action="store_true", help="Download Dhan scrip-master CSV if missing")
    parser.add_argument("--ignore-market-hours", action="store_true", help="Connect even outside NSE market hours")
    parser.add_argument("--dry-run", action="store_true", help="Queue outputs locally; never connect to Postgres")
    parser.add_argument("--replay", type=str, default=None, help="Replay a 1m futures CSV offline")
    parser.add_argument("--synthetic-demo", action="store_true", help="Run deterministic synthetic NIFTY futures session")
    parser.add_argument("--max-bars", type=int, default=None, help="Max bars to process in --replay mode")
    parser.add_argument("--bucket-size", type=float, default=1.0, help="Footprint & VP price bucket size (default 1.0)")
    parser.add_argument("--big-trade-qty", type=int, default=650, help="Big trade threshold in qty (default 650 = 10 lots)")
    parser.add_argument("--status-file", type=str, default=str(DEFAULT_STATUS_PATH), help="Health status JSON output path")
    parser.add_argument("--fallback-file", type=str, default=str(DEFAULT_FALLBACK_PATH), help="Local JSONL fallback queue path")
    parser.add_argument("--depth-sample-every", type=int, default=10, help="Persist every Nth depth snapshot (plus any with walls)")
    parser.add_argument("--with-tunnel", action="store_true", help="Also supervise the SSH tunnel in this process")
    parser.add_argument("--trust-new-host", action="store_true", help="With --with-tunnel: record unknown SSH host key")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    offline = bool(args.replay or args.synthetic_demo)
    engine = OrderflowEngine(
        OrderflowConfig(
            bucket_size=args.bucket_size,
            big_trade_qty=args.big_trade_qty,
        )
    )
    status_path = Path(args.status_file)
    fallback_path = Path(args.fallback_file)

    if offline:
        contract = resolve_front_month_nifty_futures(
            security_id_override=args.security_id or "53001",
            symbol_override=args.symbol or "NIFTY-Dec2026-FUT",
        )
        storage = OrderflowStorage(
            settings=None,
            fallback_path=fallback_path,
            dry_run=True if args.dry_run else False,
        )
        if args.replay:
            feed = ReplayFeedAdapter(args.replay, contract=contract, max_bars=args.max_bars)
            status = run_offline_feed(
                mode="replay",
                feed_items=feed.stream(),
                contract=contract,
                engine=engine,
                storage=storage,
                status_path=status_path,
                depth_sample_every=args.depth_sample_every,
            )
        else:
            feed = SyntheticDemoFeed(contract=contract)
            status = run_offline_feed(
                mode="synthetic_demo",
                feed_items=feed.stream(),
                contract=contract,
                engine=engine,
                storage=storage,
                status_path=status_path,
                depth_sample_every=args.depth_sample_every,
            )
        print(json.dumps(status, indent=2))
        return 0

    # Live WebSocket mode
    settings = get_settings()
    print("Config (no secrets):", settings.safe_summary())

    contract = resolve_front_month_nifty_futures(
        security_id_override=args.security_id,
        symbol_override=args.symbol,
        scrip_master_csv=args.scrip_master,
        allow_download=args.download_scrip_master,
    )
    log.info("Resolved contract: %s", contract)

    tunnel = None
    if args.with_tunnel and not args.dry_run:
        from fo_scanner.tunnel.cli import start_background
        from fo_scanner.tunnel.credentials import build_config
        from fo_scanner.tunnel.errors import TunnelError

        try:
            tunnel_cfg = build_config()
            if tunnel_cfg.local_port != settings.db_port:
                log.error(
                    "TUNNEL_LOCAL_PORT (%s) != DB_PORT (%s)",
                    tunnel_cfg.local_port,
                    settings.db_port,
                )
                return 2
            tunnel = start_background(trust_new_host=args.trust_new_host)
        except TunnelError as exc:
            log.error("Could not start SSH tunnel: %s", exc)
            return 2

    if not args.dry_run:
        ensure_schema(settings)

    storage = OrderflowStorage(
        settings=settings,
        fallback_path=fallback_path,
        dry_run=args.dry_run,
    )

    started = time.monotonic()
    ticks_processed = 0
    depth_processed = 0
    bars_closed = 0
    events_emitted = 0
    event_counts: Counter[str] = Counter()
    last_status_write = 0.0

    # Live GEX + Orderflow signal pipeline (fail-safe; skipped for --dry-run live mode)
    gex_cache = None if args.dry_run else LatestGexCache(settings=settings, underlying="NIFTY")
    signal_pipeline = OrderflowSignalPipeline(
        storage,
        gex_cache.get if gex_cache is not None else None,
        enabled=gex_cache is not None,
    )

    def maybe_write_status(force: bool = False) -> None:
        nonlocal last_status_write
        now_m = time.monotonic()
        if not force and (now_m - last_status_write) < 5.0:
            return
        last_status_write = now_m
        status = _build_status(
            mode="live_dry_run" if args.dry_run else "live",
            contract=contract,
            engine=engine,
            storage=storage,
            started_mono=started,
            ticks_processed=ticks_processed,
            depth_processed=depth_processed,
            bars_closed=bars_closed,
            events_emitted=events_emitted,
            event_counts=event_counts,
            market_feed_connected=streamer.health.market_feed_connected,
            depth_feed_connected=streamer.health.depth_feed_connected,
            signals_emitted=signal_pipeline.signals_emitted,
        )
        write_health_status(status_path, status)

    def handle_tick(tick: FuturesTick) -> None:
        nonlocal ticks_processed, bars_closed, events_emitted
        closed_bars, events = engine.on_tick(tick)
        ticks_processed += 1
        for bar in closed_bars:
            storage.save_bar(bar)
            bars_closed += 1
        for ev in events:
            storage.save_event(ev)
            events_emitted += 1
            event_counts[ev.event_type] += 1
        if closed_bars:
            # Events returned with a tick belong to the bar(s) it closed.
            for i, bar in enumerate(closed_bars):
                signal_pipeline.on_bar_closed(bar, events if i == len(closed_bars) - 1 else ())
        else:
            signal_pipeline.add_events(events)
        maybe_write_status()

    def handle_depth(snap: DepthSnapshot) -> None:
        nonlocal depth_processed, events_emitted
        annotated, events = engine.on_depth(snap)
        depth_processed += 1
        if depth_processed % args.depth_sample_every == 0 or annotated.walls:
            storage.save_depth_snapshot(annotated)
        for ev in events:
            storage.save_event(ev)
            events_emitted += 1
            event_counts[ev.event_type] += 1
        signal_pipeline.add_events(events)
        maybe_write_status()

    streamer = DhanOrderflowStreamer(
        client_id=settings.dhan_client_id,
        access_token=settings.dhan_access_token.get_secret_value(),
        contract=contract,
        on_tick=handle_tick,
        on_depth=handle_depth,
        ignore_market_hours=args.ignore_market_hours,
    )

    grading_stop = None if args.dry_run else _start_periodic_grading()
    try:
        asyncio.run(streamer.run())
    except KeyboardInterrupt:
        log.info("Stopped by user (Ctrl+C).")
    finally:
        final_bar, final_events = engine.flush()
        if final_bar is not None:
            storage.save_bar(final_bar)
            bars_closed += 1
        for ev in final_events:
            storage.save_event(ev)
            events_emitted += 1
            event_counts[ev.event_type] += 1
        if final_bar is not None:
            signal_pipeline.on_bar_closed(final_bar, final_events)
        else:
            signal_pipeline.add_events(final_events)
        maybe_write_status(force=True)
        if grading_stop is not None:
            grading_stop.set()
            grade_signals_safely("shutdown")
        if tunnel is not None:
            tunnel.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
