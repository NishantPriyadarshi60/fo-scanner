from contextlib import contextmanager
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import fo_scanner.recorder.chain_recorder as cr
from fo_scanner.market_calendar import IST
from fo_scanner.providers.dhan_adapter import (
    BANKNIFTY,
    NIFTY,
    DhanAuthError,
    DhanRateLimitError,
)
from fo_scanner.recorder.chain_recorder import ChainRecorder, ChainTarget

T1 = ChainTarget(NIFTY, date(2026, 12, 15))
T2 = ChainTarget(NIFTY, date(2026, 12, 22))


class _Stop(BaseException):
    pass


def _recorder(monkeypatch) -> ChainRecorder:
    rec = ChainRecorder.__new__(ChainRecorder)
    rec.settings = SimpleNamespace(
        recorder_respect_market_hours=False,
        chain_cycle_target_sec=0.0,
        chain_min_interval_sec=0.0,
    )
    rec.adapter = SimpleNamespace(option_chain=lambda u, e: SimpleNamespace(legs=[], underlying_ltp=1.0, underlying=NIFTY, expiry=None))
    rec.store = MagicMock()
    rec.store.insert_snapshot.return_value = 1
    rec.include_banknifty = False
    rec.expiries_per_underlying = 2
    rec._targets = []
    rec._targets_resolved_on = None
    rec._rate_limit_hits = 0
    rec._cycle_failed_targets = 0
    rec.fallback = None

    @contextmanager
    def fake_connect(settings=None):
        yield MagicMock()

    monkeypatch.setattr(cr, "connect", fake_connect)
    # Weekday, mid-session, not a holiday.
    monkeypatch.setattr(cr, "now_ist", lambda: datetime(2026, 12, 10, 12, 0, tzinfo=IST))
    monkeypatch.setattr(
        cr,
        "warn_if_token_expiring",
        lambda token: SimpleNamespace(seconds_remaining=None),
    )
    rec.settings.dhan_access_token = SimpleNamespace(get_secret_value=lambda: "x")
    return rec


def _run(monkeypatch, rec, sleeps_to_stop: int, on_sleep=None):
    """Run the loop; stop once `sleeps_to_stop` sleeps have happened."""
    sleeps: list[float] = []

    def fake_sleep(sec):
        sleeps.append(sec)
        if on_sleep:
            on_sleep(len(sleeps))
        if len(sleeps) >= sleeps_to_stop:
            raise _Stop

    monkeypatch.setattr(cr.time, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        rec.run_loop()
    return sleeps


def test_backoff_escalates_across_consecutive_rate_limited_cycles(monkeypatch):
    rec = _recorder(monkeypatch)

    def boom(u, e):
        raise DhanRateLimitError("RL001")

    rec.adapter.option_chain = boom
    monkeypatch.setattr(rec, "resolve_targets", lambda: [T1, T2])
    sleeps = _run(monkeypatch, rec, 5)
    assert sleeps == [15.0, 30.0, 60.0, 120.0, 120.0]


def test_no_reset_when_one_target_succeeds_and_other_rate_limited(monkeypatch):
    rec = _recorder(monkeypatch)

    def chain(u, e):
        if e == T2.expiry:
            raise DhanRateLimitError("RL001")
        return SimpleNamespace(legs=[], underlying_ltp=1.0, underlying=NIFTY, expiry=None)

    rec.adapter.option_chain = chain
    monkeypatch.setattr(rec, "resolve_targets", lambda: [T1, T2])
    sleeps = _run(monkeypatch, rec, 3)
    assert sleeps == [15.0, 30.0, 60.0]


def test_reset_after_clean_cycle(monkeypatch):
    rec = _recorder(monkeypatch)
    state = {"limited": True}

    def chain(u, e):
        if state["limited"]:
            raise DhanRateLimitError("RL001")
        return SimpleNamespace(legs=[], underlying_ltp=1.0, underlying=NIFTY, expiry=None)

    rec.adapter.option_chain = chain
    monkeypatch.setattr(rec, "resolve_targets", lambda: [T1, T2])

    def on_sleep(n):
        # Two rate-limited cycles (15, 30), then let the next cycles succeed.
        if n == 2:
            state["limited"] = False

    sleeps = _run(monkeypatch, rec, 4, on_sleep)
    # 15, 30 from the limited cycles; then clean cycles sleep 0 (cycle target 0).
    assert sleeps == [15.0, 30.0, 0.0, 0.0]
    assert rec._rate_limit_hits == 0

    # Rate limit again starts from the bottom of the ladder.
    state["limited"] = True
    sleeps = _run(monkeypatch, rec, 1)
    assert sleeps == [15.0]


@pytest.mark.parametrize(
    "exc, expected_sleep",
    [
        (DhanRateLimitError("RL001"), [15.0, 30.0]),
        (DhanAuthError("bad token"), [300.0, 300.0]),
        (RuntimeError("boom"), [15.0, 15.0]),
    ],
)
def test_startup_resolve_errors_do_not_escape_run_loop(monkeypatch, exc, expected_sleep):
    rec = _recorder(monkeypatch)

    def bad_resolve():
        raise exc

    monkeypatch.setattr(rec, "resolve_targets", bad_resolve)
    sleeps = _run(monkeypatch, rec, 2)
    assert sleeps == expected_sleep


def test_outside_hours_drains_fallback_instead_of_only_sleeping(monkeypatch):
    rec = _recorder(monkeypatch)
    rec.settings.recorder_respect_market_hours = True
    calls = {"n": 0}
    state = {"pending": 2}

    class FakeFallback:
        def pending_count(self):
            return state["pending"]

    rec.fallback = FakeFallback()

    def fake_flush(*, limit=8, refresh_workbook=True):
        calls["n"] += 1
        assert limit == cr.OFF_HOURS_FLUSH_LIMIT
        assert refresh_workbook is False
        state["pending"] = max(0, state["pending"] - 1)
        return 1

    monkeypatch.setattr(rec, "flush_fallback", fake_flush)
    # After session close.
    monkeypatch.setattr(cr, "now_ist", lambda: datetime(2026, 12, 15, 16, 0, tzinfo=IST))
    monkeypatch.setattr(cr, "is_nse_fo_holiday", lambda d=None: False)
    monkeypatch.setattr(cr, "market_session_open", lambda now=None: False)

    sleeps = _run(monkeypatch, rec, 2)
    assert calls["n"] == 2
    # Drain batches no longer sleep between themselves; once the queue is empty
    # the loop falls through to the normal outside-hours sleep.
    assert sleeps == [60.0, 60.0]
