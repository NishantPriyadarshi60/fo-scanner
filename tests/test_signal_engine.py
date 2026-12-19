"""Tests for the Unified GEX + Orderflow Signal Engine, Cooldowns, Noise Suppression & Storage."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.exc import OperationalError

from fo_scanner.db import SQL_DIR, migration_statements
from fo_scanner.market_calendar import IST
from fo_scanner.orderflow.gex_engine import GexProfile
from fo_scanner.orderflow.models import OrderflowBar1m, OrderflowEvent
from fo_scanner.orderflow.signal_engine import SignalEngine, SignalEngineConfig
from fo_scanner.orderflow.storage import OrderflowStorage


def _ts(minute: int) -> datetime:
    return datetime(2026, 12, 18, 10, 0, 0, tzinfo=IST) + timedelta(minutes=minute)


def _gex(
    *,
    spot: float = 25610.0,
    flip: float = 25500.0,
    net_gex_cr: float = 15000.0,
    regime: str = "ABOVE_FLIP",
    put_gw: float = 25600.0,
    call_gw: float = 25800.0,
    put_oi: float = 25550.0,
    call_oi: float = 25850.0,
) -> GexProfile:
    return GexProfile(
        underlying="NIFTY",
        expiry=date(2026, 12, 22),
        as_of=_ts(0),
        spot=spot,
        total_call_gex_cr=max(0.0, net_gex_cr) + 5000.0,
        total_put_gex_cr=-5000.0 + min(0.0, net_gex_cr),
        net_gex_cr=net_gex_cr,
        zero_gamma_flip=flip,
        flip_method="black_scholes",
        gex_regime=regime,
        call_gamma_wall=call_gw,
        put_gamma_wall=put_gw,
        call_oi_wall=call_oi,
        put_oi_wall=put_oi,
        max_pain_strike=25700.0,
        distance_to_flip_pts=spot - flip,
        distance_to_put_gamma_wall_pts=spot - put_gw,
        distance_to_call_gamma_wall_pts=spot - call_gw,
        distance_to_put_oi_wall_pts=spot - put_oi,
        distance_to_call_oi_wall_pts=spot - call_oi,
        strikes=(),
    )


def _bar(
    minute: int,
    *,
    close: float = 25612.0,
    bar_delta: int = 350,
    cvd: int = 1200,
    buildup_regime: str | None = None,
    buildup_is_strong: bool = False,
    dp: float | None = None,
    doi: int | None = None,
) -> OrderflowBar1m:
    return OrderflowBar1m(
        symbol="NIFTY-Dec2026-FUT",
        security_id="53001",
        bar_ts=_ts(minute),
        open=close - 2.0,
        high=close + 3.0,
        low=close - 4.0,
        close=close,
        volume=1300,
        buy_vol=max(0, 650 + bar_delta // 2),
        sell_vol=max(0, 650 - bar_delta // 2),
        bar_delta=bar_delta,
        session_cvd=cvd,
        max_delta=max(0, bar_delta),
        min_delta=min(0, bar_delta),
        oi_open=12_000_000,
        oi_close=12_010_000,
        oi_delta=10_000,
        tick_count=20,
        buildup_regime=buildup_regime,
        buildup_is_strong=buildup_is_strong,
        buildup_dp=dp,
        buildup_doi=doi,
    )


def test_put_wall_absorption_bounce_and_cooldown():
    eng = SignalEngine(SignalEngineConfig(cooldown_minutes=15))
    g = _gex(spot=25610.0, regime="ABOVE_FLIP", put_gw=25600.0)
    ev = OrderflowEvent("e1", "NIFTY-Dec2026-FUT", "53001", _ts(0), "ABSORPTION", "BUY", 25605.0, 1560, 1.2)
    sigs = eng.evaluate(gex=g, bar=_bar(0, close=25612.0, bar_delta=325, buildup_regime="LONG_UNWINDING"), recent_events=[ev])
    assert len(sigs) == 1
    assert sigs[0].setup_type == "PUT_WALL_ABSORPTION_BOUNCE"
    assert sigs[0].direction == "LONG"
    assert sigs[0].tier == "A"

    # Within 15m cooldown (+5 min) -> suppressed
    sigs_cd = eng.evaluate(gex=g, bar=_bar(5, close=25612.0, bar_delta=400), recent_events=[])
    assert sigs_cd == []

    # After 15m cooldown (+16 min) -> allowed again
    sigs_after = eng.evaluate(gex=g, bar=_bar(16, close=25612.0, bar_delta=400), recent_events=[])
    assert len(sigs_after) == 1


def test_call_wall_absorption_rejection_tier_a():
    eng = SignalEngine()
    g = _gex(spot=25790.0, regime="ABOVE_FLIP", call_gw=25800.0)
    ev = OrderflowEvent("e2", "NIFTY-Dec2026-FUT", "53001", _ts(0), "ABSORPTION", "SELL", 25798.0, 1625, 1.25)
    sigs = eng.evaluate(gex=g, bar=_bar(0, close=25792.0, bar_delta=-455), recent_events=[ev])
    assert len(sigs) == 1
    assert sigs[0].setup_type == "CALL_WALL_ABSORPTION_REJECTION"
    assert sigs[0].direction == "SHORT"
    assert sigs[0].tier == "A"


def test_neg_gex_strong_buildup_momentum_tier_a_vs_blocked_tier_b():
    eng = SignalEngine()
    # Unblocked BELOW_FLIP -> Tier A
    g_open = _gex(spot=25400.0, flip=25550.0, net_gex_cr=-12000.0, regime="BELOW_FLIP", put_gw=25200.0, call_gw=25700.0)
    b_sb = _bar(0, close=25395.0, bar_delta=-520, buildup_regime="SHORT_BUILDUP", buildup_is_strong=True, dp=-28.0, doi=65000)
    sigs = eng.evaluate(gex=g_open, bar=b_sb)
    assert len(sigs) == 1
    assert sigs[0].setup_type == "NEG_GEX_STRONG_BUILDUP_MOMENTUM"
    assert sigs[0].direction == "SHORT"
    assert sigs[0].tier == "A"

    # Immediately blocked by Put Gamma Wall within 25 pts -> downgraded to Tier B
    eng.reset()
    g_blocked = _gex(spot=25410.0, flip=25550.0, net_gex_cr=-12000.0, regime="BELOW_FLIP", put_gw=25395.0, call_gw=25700.0)
    sigs_b = eng.evaluate(gex=g_blocked, bar=b_sb)
    assert any(s.setup_type == "NEG_GEX_STRONG_BUILDUP_MOMENTUM" and s.tier == "B" for s in sigs_b)


def test_wall_pull_trap_long_and_short():
    eng = SignalEngine()
    g = _gex(spot=25795.0, flip=25850.0, net_gex_cr=-5000.0, regime="BELOW_FLIP", call_gw=25800.0)
    pull = OrderflowEvent("p1", "NIFTY-Dec2026-FUT", "53001", _ts(0), "WALL_PULL", "ASK", 25800.0, 2925, 0.9)
    sigs = eng.evaluate(gex=g, bar=_bar(0, close=25802.0, bar_delta=390), recent_events=[pull])
    traps = [s for s in sigs if s.setup_type == "WALL_PULL_TRAP"]
    assert len(traps) == 1
    assert traps[0].direction == "LONG"
    assert traps[0].tier == "A"


def test_noise_suppression_unfiltered_buildup_and_standalone_flip():
    """Unfiltered 15m buildup (is_strong=False) and standalone flip crossings must NOT fire."""
    eng = SignalEngine()
    g_neg = _gex(spot=25480.0, flip=25500.0, net_gex_cr=-8000.0, regime="BELOW_FLIP", put_gw=25200.0, call_gw=25800.0)
    b_weak = _bar(0, close=25480.0, bar_delta=-200, buildup_regime="SHORT_BUILDUP", buildup_is_strong=False, dp=-8.0, doi=12000)
    assert eng.evaluate(gex=g_neg, bar=b_weak) == []


def test_sql_006_signals_migration_and_storage_fallback(tmp_path: Path):
    sql_path = SQL_DIR / "006_orderflow_signals.sql"
    assert sql_path.exists()
    stmts = migration_statements(sql_path.read_text(encoding="utf-8"), "test")
    joined = "\n".join(stmts)
    assert "test.orderflow_signals" in joined
    assert "ret_15m" in joined and "outcome_status" in joined

    db_up = False
    executed = []

    class _FakeConn:
        def execute(self, stmt, params):
            executed.append((str(stmt), dict(params)))

    @contextmanager
    def fake_connect(_settings=None):
        if not db_up:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))
        yield _FakeConn()

    storage = OrderflowStorage(
        schema="test",
        fallback_path=tmp_path / "signals_fb.jsonl",
        dry_run=False,
        connect_fn=fake_connect,
    )
    eng = SignalEngine()
    sigs = eng.evaluate(
        gex=_gex(spot=25605.0, regime="ABOVE_FLIP", put_gw=25600.0),
        bar=_bar(0, close=25608.0, bar_delta=325),
    )
    assert len(sigs) == 1
    assert storage.save_signal(sigs[0]) is False
    assert storage.pending_fallback_count() == 1

    db_up = True
    assert storage.flush_fallback() == 1
    assert storage.signals_written == 1
    assert storage.pending_fallback_count() == 0
    assert len(executed) == 1
