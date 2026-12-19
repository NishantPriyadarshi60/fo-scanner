"""Tests for the Orderflow Analytics Engine (Lee-Ready, Footprint, VP, Big Trades, 15m Buildup)."""

from __future__ import annotations

from datetime import datetime, timedelta

from fo_scanner.market_calendar import IST
from fo_scanner.orderflow.engine import OrderflowConfig, OrderflowEngine, SessionVolumeProfile
from fo_scanner.orderflow.models import DepthLevel, DepthSnapshot, FuturesTick


def _ts(minute: int, sec: int = 0) -> datetime:
    return datetime(2026, 12, 18, 9, 15, 0, tzinfo=IST) + timedelta(minutes=minute, seconds=sec)


def test_lee_ready_quote_rule_and_duplicate_volume_guard():
    engine = OrderflowEngine(OrderflowConfig(bucket_size=1.0, big_trade_qty=650))

    # Tick 1: at ask -> BUY (first packet uses LTQ=130)
    engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 1), ltp=25800.5, ltq=130, volume=1000, best_bid=25800.0, best_ask=25800.5)
    )
    assert engine.session_cvd == 130

    # Tick 2: duplicate cumulative volume (still 1000) -> must NOT double count!
    engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 2), ltp=25800.5, ltq=130, volume=1000, best_bid=25800.0, best_ask=25800.5)
    )
    assert engine.session_cvd == 130

    # Tick 3: at bid -> SELL (delta vol = 260)
    engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 3), ltp=25800.0, ltq=260, volume=1260, best_bid=25800.0, best_ask=25800.5)
    )
    assert engine.session_cvd == 130 - 260

    # Tick 4: midpoint (25800.25) with uptick from 25800.0 -> BUY (delta vol = 65)
    engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 4), ltp=25800.25, ltq=65, volume=1325, best_bid=25800.0, best_ask=25800.5)
    )
    assert engine.session_cvd == 130 - 260 + 65

    # Tick 5: stale/lower volume packet -> ignored
    engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 5), ltp=25800.0, ltq=65, volume=1200, best_bid=25800.0, best_ask=25800.5)
    )
    assert engine.session_cvd == -65


def test_20_depth_top_of_book_overrides_stale_tick_quotes():
    engine = OrderflowEngine()
    depth = DepthSnapshot(
        symbol="NIFTY-FUT",
        security_id="53001",
        ts=_ts(0, 10),
        bids=(DepthLevel(25800.0, 500, 3),),
        asks=(DepthLevel(25800.5, 500, 3),),
    )
    engine.on_depth(depth)

    # Tick carries missing quotes, but 20-depth top-of-book is 1s old -> ltp=25800.5 classified as BUY
    engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 11), ltp=25800.5, ltq=195, volume=195, best_bid=None, best_ask=None)
    )
    assert engine.session_cvd == 195


def test_1m_footprint_diagonal_imbalances_and_big_trade():
    engine = OrderflowEngine(
        OrderflowConfig(bucket_size=1.0, big_trade_qty=650, imbalance_ratio=3.0, imbalance_min_vol=195)
    )

    # Minute 0: sell 65 at 25800, then big buy 780 at 25801 -> 780:65 = 12.0x bullish diagonal imbalance + BIG_TRADE
    _, ev1 = engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 5), ltp=25800.0, ltq=65, volume=65, oi=10_000_000, best_bid=25800.0, best_ask=25800.5)
    )
    assert ev1 == []

    _, ev2 = engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(0, 15), ltp=25801.0, ltq=780, volume=845, oi=10_005_000, best_bid=25800.5, best_ask=25801.0)
    )
    assert any(e.event_type == "BIG_TRADE" and e.side == "BUY" and e.qty == 780 for e in ev2)

    # Tick in minute 1 closes minute 0 bar
    bars, _ = engine.on_tick(
        FuturesTick("NIFTY-FUT", "53001", _ts(1, 0), ltp=25801.5, ltq=65, volume=910, oi=10_006_000, best_bid=25801.0, best_ask=25801.5)
    )
    assert len(bars) == 1
    bar = bars[0]
    assert bar.open == 25800.0
    assert bar.high == 25801.0
    assert bar.low == 25800.0
    assert bar.close == 25801.0
    assert bar.volume == 845
    assert bar.buy_vol == 780
    assert bar.sell_vol == 65
    assert bar.bar_delta == 715
    assert bar.oi_open == 10_000_000
    assert bar.oi_close == 10_005_000
    assert bar.oi_delta == 5_000
    assert len(bar.imbalances) == 1
    assert bar.imbalances[0]["side"] == "BUY"
    assert bar.imbalances[0]["price"] == 25801.0
    assert bar.imbalances[0]["ratio"] == 12.0


def test_session_volume_profile_poc_vah_val():
    vp = SessionVolumeProfile(bucket_size=1.0, value_area_pct=0.70)
    # Symmetric distribution centered at 25800
    distribution = {
        25797.0: 50,
        25798.0: 100,
        25799.0: 250,
        25800.0: 400,  # POC
        25801.0: 250,
        25802.0: 100,
        25803.0: 50,
    }
    for px, vol in distribution.items():
        vp.add(px, vol)
    snap = vp.snapshot()
    assert snap.poc == 25800.0
    assert snap.total_volume == 1200
    # 70% of 1200 = 840; 25800 (400) + 25801 (250) + 25799 (250) = 900 >= 840
    assert snap.val == 25799.0
    assert snap.vah == 25801.0
    assert snap.hvns[0] == (25800.0, 400)


def test_15m_buildup_regime_and_strong_top_40_flag():
    engine = OrderflowEngine(
        OrderflowConfig(
            buildup_window_minutes=15,
            default_strong_dp=18.0,
            default_strong_doi=35_000,
        )
    )

    cum_vol = 0
    price = 25800.0
    oi = 12_000_000
    all_bars = []
    all_events = []

    # 17 minutes of steady +2.0 pt/min and +3,000 OI/min -> 15m delta = +30 pts, +45,000 OI -> STRONG LONG_BUILDUP
    for m in range(18):
        price += 2.0
        oi += 3_000
        cum_vol += 260
        bars, events = engine.on_tick(
            FuturesTick(
                "NIFTY-FUT",
                "53001",
                _ts(m, 10),
                ltp=price,
                ltq=260,
                volume=cum_vol,
                oi=oi,
                best_bid=price - 0.5,
                best_ask=price,
            )
        )
        all_bars.extend(bars)
        all_events.extend(events)

    last_bar, last_events = engine.flush()
    assert last_bar is not None
    all_bars.append(last_bar)
    all_events.extend(last_events)

    assert len(all_bars) == 18
    final_bar = all_bars[-1]
    assert final_bar.buildup_regime == "LONG_BUILDUP"
    assert final_bar.buildup_is_strong is True
    assert final_bar.buildup_dp == 30.0
    assert final_bar.buildup_doi == 45_000
    assert any(e.event_type == "STRONG_BUILDUP_15M" and e.side == "BULLISH" for e in all_events)
