from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from fo_scanner.market_calendar import IST
from fo_scanner.providers.dhan_adapter import NIFTY
from fo_scanner.recorder.chain_recorder import ChainRecorder, ChainTarget


def _recorder(listed: list[date]) -> ChainRecorder:
    rec = ChainRecorder.__new__(ChainRecorder)
    rec.settings = SimpleNamespace()
    rec.adapter = SimpleNamespace(expiry_list=lambda _u: listed)
    rec.store = MagicMock()
    rec.include_banknifty = False
    rec.expiries_per_underlying = 2
    rec._targets = []
    rec._targets_resolved_on = None
    rec._rate_limit_hits = 0
    rec.fallback = None
    return rec


def test_resolve_targets_filters_expired_before_taking_two(monkeypatch):
    rec = _recorder(
        [
            date(2026, 12, 15),
            date(2026, 12, 22),
            date(2026, 12, 29),
        ]
    )
    monkeypatch.setattr(
        "fo_scanner.recorder.chain_recorder.now_ist",
        lambda: datetime(2026, 12, 15, 15, 31, tzinfo=IST),
    )
    targets = rec.resolve_targets()
    assert [t.expiry for t in targets] == [date(2026, 12, 22), date(2026, 12, 29)]
    assert all(isinstance(t, ChainTarget) for t in targets)
    assert targets[0].underlying == NIFTY


def test_refresh_not_needed_after_expired_front_is_dropped(monkeypatch):
    rec = _recorder(
        [
            date(2026, 12, 15),
            date(2026, 12, 22),
            date(2026, 12, 29),
        ]
    )
    frozen = datetime(2026, 12, 15, 15, 31, tzinfo=IST)
    monkeypatch.setattr("fo_scanner.recorder.chain_recorder.now_ist", lambda: frozen)
    targets = rec.resolve_targets()
    assert rec._targets_need_refresh(targets) is False
