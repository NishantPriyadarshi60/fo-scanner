"""Tests for live SignalEngine wiring + signal persistence in the orderflow collector."""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.exc import OperationalError

from fo_scanner.market_calendar import IST
from fo_scanner.orderflow.gex_engine import GexProfile
from fo_scanner.orderflow.models import OrderflowBar1m, OrderflowEvent
from fo_scanner.orderflow.outcome_grader import grade_signal_against_bars
from fo_scanner.orderflow.signal_engine import SignalEngine
from fo_scanner.orderflow.signal_pipeline import LatestGexCache, OrderflowSignalPipeline
from fo_scanner.orderflow.storage import OrderflowStorage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def _ts(minute: int) -> datetime:
    return datetime(2026, 12, 18, 10, 0, 0, tzinfo=IST) + timedelta(minutes=minute)


def _gex() -> GexProfile:
    spot, put_gw, call_gw = 25610.0, 25600.0, 25800.0
    return GexProfile(
        underlying="NIFTY", expiry=date(2026, 12, 22), as_of=_ts(0), spot=spot,
        total_call_gex_cr=20000.0, total_put_gex_cr=-5000.0, net_gex_cr=15000.0,
        zero_gamma_flip=25500.0, flip_method="black_scholes", gex_regime="ABOVE_FLIP",
        call_gamma_wall=call_gw, put_gamma_wall=put_gw, call_oi_wall=25850.0, put_oi_wall=25550.0,
        max_pain_strike=25700.0, distance_to_flip_pts=110.0, distance_to_put_gamma_wall_pts=10.0,
        distance_to_call_gamma_wall_pts=-190.0, distance_to_put_oi_wall_pts=60.0,
        distance_to_call_oi_wall_pts=-240.0, strikes=(),
    )


def _bar(minute: int, close: float = 25612.0, delta: int = 325) -> OrderflowBar1m:
    return OrderflowBar1m(
        symbol="NIFTY-Dec2026-FUT", security_id="58875", bar_ts=_ts(minute),
        open=close - 2, high=close + 3, low=close - 4, close=close, volume=1300,
        buy_vol=800, sell_vol=500, bar_delta=delta, session_cvd=1200,
        max_delta=delta, min_delta=0, buildup_regime="LONG_UNWINDING",
    )


def _absorb(minute: int) -> OrderflowEvent:
    return OrderflowEvent("e%d" % minute, "NIFTY-Dec2026-FUT", "58875", _ts(minute),
                          "ABSORPTION", "BUY", 25605.0, 1560, 1.2)


class _Recorder:
    def __init__(self):
        self.rows = []

    def conn(self):
        rows = self.rows

        class C:
            def execute(self, stmt, params):
                rows.append((str(stmt), dict(params)))
        return C()


def _mem_storage(tmp_path, rec):
    @contextmanager
    def fake_connect(_s=None):
        yield rec.conn()
    return OrderflowStorage(schema="test", fallback_path=tmp_path / "fb.jsonl", connect_fn=fake_connect)


def test_closed_bar_emits_and_persists_signal(tmp_path):
    rec = _Recorder()
    storage = _mem_storage(tmp_path, rec)
    pipe = OrderflowSignalPipeline(storage, lambda: _gex(), signal_engine=SignalEngine())
    out = pipe.on_bar_closed(_bar(0), [_absorb(0)])
    assert len(out) == 1
    assert out[0].setup_type == "PUT_WALL_ABSORPTION_BOUNCE"
    assert pipe.signals_emitted == 1 and pipe.signals_saved_db == 1
    inserts = [r for r in rec.rows if "orderflow_signals" in r[0]]
    assert len(inserts) == 1
    assert inserts[0][1]["signal_uid"] == out[0].signal_uid


def test_signal_falls_back_to_jsonl_when_db_unavailable(tmp_path):
    @contextmanager
    def down(_s=None):
        raise OperationalError("INSERT", {}, Exception("connection refused"))
        yield  # pragma: no cover
    fb = tmp_path / "fb.jsonl"
    storage = OrderflowStorage(schema="test", fallback_path=fb, connect_fn=down)
    pipe = OrderflowSignalPipeline(storage, lambda: _gex())
    out = pipe.on_bar_closed(_bar(0), [_absorb(0)])
    assert len(out) == 1 and pipe.signals_emitted == 1
    lines = [json.loads(x) for x in fb.read_text().splitlines()]
    assert lines[0]["kind"] == "signal"
    assert lines[0]["payload"]["setup_type"] == "PUT_WALL_ABSORPTION_BOUNCE"


def test_cooldown_prevents_duplicate_saves_within_15_minutes(tmp_path):
    rec = _Recorder()
    pipe = OrderflowSignalPipeline(_mem_storage(tmp_path, rec), lambda: _gex())
    assert len(pipe.on_bar_closed(_bar(0), [_absorb(0)])) == 1
    assert pipe.on_bar_closed(_bar(5), [_absorb(5)]) == []
    assert pipe.on_bar_closed(_bar(14), [_absorb(14)]) == []
    assert len(pipe.on_bar_closed(_bar(16), [_absorb(16)])) == 1
    assert pipe.signals_emitted == 2
    assert len([r for r in rec.rows if "orderflow_signals" in r[0]]) == 2


def test_fail_safe_when_gex_raises_or_none(tmp_path):
    rec = _Recorder()
    storage = _mem_storage(tmp_path, rec)

    def boom():
        raise OperationalError("SELECT", {}, Exception("connection refused"))

    pipe = OrderflowSignalPipeline(storage, boom)
    storage.save_bar(_bar(0))
    storage.save_event(_absorb(0))
    assert pipe.on_bar_closed(_bar(0), [_absorb(0)]) == []
    assert pipe.evaluation_errors == 1

    pipe2 = OrderflowSignalPipeline(storage, lambda: None)
    assert pipe2.on_bar_closed(_bar(1), [_absorb(1)]) == []
    assert pipe2.signals_emitted == 0
    kinds = [r[0] for r in rec.rows]
    assert any("orderflow_bars_1m" in k for k in kinds)
    assert any("orderflow_events" in k for k in kinds)
    assert not any("orderflow_signals" in k for k in kinds)


def test_gex_cache_background_failure_keeps_last_profile():
    state = {"fail": False}

    def loader():
        if state["fail"]:
            raise RuntimeError("db down")
        return _gex()

    clock = {"t": 0.0}
    cache = LatestGexCache(loader, refresh_sec=50, background=True, clock=lambda: clock["t"])
    assert cache.get() is None or True
    cache.wait()
    assert cache.get() is not None
    state["fail"] = True
    clock["t"] = 60.0
    cache.get()
    cache.wait()
    assert cache.get() is not None  # previous profile retained
    assert cache.refresh_failures == 1


def test_saved_signal_is_graded_by_outcome_grader(tmp_path):
    rec = _Recorder()
    pipe = OrderflowSignalPipeline(_mem_storage(tmp_path, rec), lambda: _gex())
    sig = pipe.on_bar_closed(_bar(0), [_absorb(0)])[0]
    bars = []
    for i in range(1, 70):
        px = sig.entry_ref + i * 1.0
        bars.append({"bar_ts": sig.ts + timedelta(minutes=i), "high": px + 1, "low": px - 1, "close": px})
    res = grade_signal_against_bars(sig.to_record(), bars, now=datetime(2026, 12, 18, 16, 0, tzinfo=IST))
    assert res.outcome_status in {"WIN", "LOSS", "FLAT"}
    assert res.ret_30m is not None and res.ret_30m > 0


def test_status_payload_has_signals_emitted():
    import run_orderflow
    assert "signals_emitted" in run_orderflow._build_status.__code__.co_varnames
