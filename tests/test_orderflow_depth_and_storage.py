"""Tests for 20-Depth Analyzer, SQL migration 005, Fallback Storage, and CLI E2E."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.exc import OperationalError

from fo_scanner.db import SQL_DIR, migration_statements
from fo_scanner.market_calendar import IST
from fo_scanner.orderflow.depth_analyzer import DepthAnalyzer, DepthAnalyzerConfig
from fo_scanner.orderflow.models import DepthLevel, DepthSnapshot, OrderflowBar1m, OrderflowEvent
from fo_scanner.orderflow.storage import OrderflowStorage


def _ts(sec: int) -> datetime:
    return datetime(2026, 12, 18, 10, 0, 0, tzinfo=IST) + timedelta(seconds=sec)


def _book(
    ts: datetime,
    *,
    mid: float = 25800.0,
    base_qty: int = 325,
    bid_override: tuple[int, int] | None = None,
    ask_override: tuple[int, int] | None = None,
) -> DepthSnapshot:
    bids = [DepthLevel(round(mid - 0.5 - i * 0.5, 2), base_qty, 3) for i in range(20)]
    asks = [DepthLevel(round(mid + 0.5 + i * 0.5, 2), base_qty, 3) for i in range(20)]
    if bid_override is not None:
        idx, qty = bid_override
        bids[idx] = DepthLevel(bids[idx].price, qty, max(1, qty // 130))
    if ask_override is not None:
        idx, qty = ask_override
        asks[idx] = DepthLevel(asks[idx].price, qty, max(1, qty // 130))
    return DepthSnapshot("NIFTY-FUT", "53001", ts, tuple(bids), tuple(asks), depth_levels=20)


def test_liquidity_wall_and_spoof_pull_vs_genuine_fill():
    analyzer = DepthAnalyzer(
        DepthAnalyzerConfig(
            wall_multiplier=3.0,
            min_wall_qty=1950,
            wall_pull_drop_pct=0.60,
            wall_pull_max_traded_ratio=0.25,
        )
    )

    # 1. Ask wall of 3,250 appears at level 2 (25801.5)
    s1, ev1 = analyzer.on_depth(_book(_ts(0), ask_override=(2, 3250)))
    assert len(s1.walls) == 1
    assert any(e.event_type == "LIQUIDITY_WALL" and e.side == "ASK" and e.price == 25801.5 for e in ev1)

    # 2. Wall vanishes to 325 within 5s with 0 traded volume -> WALL_PULL (spoof!)
    _, ev2 = analyzer.on_depth(_book(_ts(5), ask_override=(2, 325)))
    pulls = [e for e in ev2 if e.event_type == "WALL_PULL"]
    assert len(pulls) == 1
    assert pulls[0].side == "ASK"
    assert pulls[0].price == 25801.5
    assert pulls[0].qty == 2925

    # 3. Bid wall of 3,250 appears at level 0 (25799.5), then gets GENUINELY FILLED (2,600 traded >= 25%)
    _, ev3 = analyzer.on_depth(_book(_ts(10), bid_override=(0, 3250)))
    assert any(e.event_type == "LIQUIDITY_WALL" and e.side == "BID" for e in ev3)
    analyzer.record_trade(_ts(12), 25799.5, 2600, "SELL")
    _, ev4 = analyzer.on_depth(_book(_ts(14), bid_override=(0, 325)))
    assert not any(e.event_type == "WALL_PULL" for e in ev4)


def test_absorption_detection_and_cooldown():
    analyzer = DepthAnalyzer(
        DepthAnalyzerConfig(
            absorption_min_qty=1300,
            absorption_zone_pts=2.0,
            absorption_window_sec=45.0,
            absorption_cooldown_sec=30.0,
        )
    )
    analyzer.on_depth(_book(_ts(0), bid_override=(0, 3900)))
    # Aggressive sells >= 1300 hit best_bid (25799.5), price does not break lower, resting bid holds
    analyzer.record_trade(_ts(5), 25799.5, 780, "SELL")
    analyzer.record_trade(_ts(10), 25799.5, 780, "SELL")
    _, ev1 = analyzer.on_depth(_book(_ts(12), bid_override=(0, 4100)))
    absorbs = [e for e in ev1 if e.event_type == "ABSORPTION"]
    assert len(absorbs) == 1
    assert absorbs[0].side == "BUY"
    assert absorbs[0].qty == 1560

    # Within 30s cooldown -> should not re-fire
    _, ev2 = analyzer.on_depth(_book(_ts(20), bid_override=(0, 4200)))
    assert not any(e.event_type == "ABSORPTION" for e in ev2)


def test_sql_005_orderflow_migration_statements():
    sql_path = SQL_DIR / "005_orderflow.sql"
    assert sql_path.exists()
    stmts = migration_statements(sql_path.read_text(encoding="utf-8"), "test")
    joined = "\n".join(stmts)
    assert "test.orderflow_bars_1m" in joined
    assert "test.orderflow_events" in joined
    assert "test.orderflow_depth_snapshots" in joined
    assert "{{SCHEMA}}" not in joined
    assert len(stmts) >= 7  # 3 tables + 4 indexes


def test_storage_fallback_queue_and_flush_on_reconnect(tmp_path: Path):
    db_up = False
    executed: list[tuple[str, dict]] = []

    class _FakeConn:
        def execute(self, stmt, params):
            executed.append((str(stmt), dict(params)))

    @contextmanager
    def fake_connect(_settings=None):
        if not db_up:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))
        yield _FakeConn()

    fallback_path = tmp_path / "orderflow_fallback.jsonl"
    storage = OrderflowStorage(
        schema="test",
        fallback_path=fallback_path,
        dry_run=False,
        connect_fn=fake_connect,
    )

    bar = OrderflowBar1m(
        symbol="NIFTY-Dec2026-FUT",
        security_id="53001",
        bar_ts=_ts(0),
        open=25800.0,
        high=25810.0,
        low=25795.0,
        close=25805.0,
        volume=1300,
        buy_vol=800,
        sell_vol=500,
        bar_delta=300,
        session_cvd=300,
        max_delta=350,
        min_delta=-50,
        oi_open=12_000_000,
        oi_close=12_005_000,
        oi_delta=5_000,
        tick_count=10,
    )
    ev = OrderflowEvent(
        event_uid="ev-001",
        symbol="NIFTY-Dec2026-FUT",
        security_id="53001",
        event_ts=_ts(5),
        event_type="BIG_TRADE",
        side="BUY",
        price=25805.0,
        qty=650,
        strength=1.0,
    )

    # DB down -> queued locally
    assert storage.save_bar(bar) is False
    assert storage.save_event(ev) is False
    assert storage.pending_fallback_count() == 2
    assert len(executed) == 0

    # DB comes back -> flush replays both records and removes fallback file
    db_up = True
    flushed = storage.flush_fallback()
    assert flushed == 2
    assert storage.pending_fallback_count() == 0
    assert not fallback_path.exists()
    assert storage.bars_written == 1
    assert storage.events_written == 1
    assert len(executed) == 2


def test_cli_synthetic_demo_end_to_end(tmp_path: Path):
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    sys.path.insert(0, str(scripts_dir))
    import run_orderflow

    status_file = tmp_path / "status.json"
    fallback_file = tmp_path / "fallback.jsonl"
    rc = run_orderflow.main(
        [
            "--synthetic-demo",
            "--dry-run",
            "--status-file",
            str(status_file),
            "--fallback-file",
            str(fallback_file),
        ]
    )
    assert rc == 0
    assert status_file.exists()
    assert fallback_file.exists()

    status = json.loads(status_file.read_text(encoding="utf-8"))
    assert status["mode"] == "synthetic_demo"
    assert status["bars_closed"] == 25
    assert status["ticks_processed"] > 100
    assert status["poc"] is not None
    assert status["vah"] is not None
    assert status["val"] is not None
    assert status["event_breakdown"].get("BIG_TRADE", 0) >= 2
    assert status["event_breakdown"].get("WALL_PULL", 0) >= 1
    assert status["event_breakdown"].get("ABSORPTION", 0) >= 1
    assert status["event_breakdown"].get("STRONG_BUILDUP_15M", 0) >= 1
