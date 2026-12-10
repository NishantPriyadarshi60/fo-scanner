from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import fo_scanner.recorder.chain_recorder as cr
from fo_scanner.market_calendar import IST
from fo_scanner.recorder.chain_recorder import ChainRecorder


class _Stop(BaseException):
    pass


def test_unknown_calendar_year_warns_once_per_day(monkeypatch, caplog):
    rec = ChainRecorder.__new__(ChainRecorder)
    rec.settings = SimpleNamespace(recorder_respect_market_hours=True)
    rec._unknown_calendar_warned_on = None
    clock = {"now": datetime(2027, 1, 4, 12, 0, tzinfo=IST)}  # Monday, unknown year
    monkeypatch.setattr(cr, "now_ist", lambda: clock["now"])

    calls = {"n": 0}

    def fake_sleep(sec):
        calls["n"] += 1
        if calls["n"] == 3:
            clock["now"] = clock["now"] + timedelta(days=1)
        if calls["n"] >= 5:
            raise _Stop

    monkeypatch.setattr(cr.time, "sleep", fake_sleep)
    with caplog.at_level("WARNING"):
        with pytest.raises(_Stop):
            rec.run_loop()

    msgs = [r.getMessage() for r in caplog.records if "No NSE holiday calendar" in r.getMessage()]
    # 3 sleeps on 4 Jan, then 2 on 5 Jan → one warning per day.
    assert len(msgs) == 2
    assert "for 2027" in msgs[0]
    assert "recording paused" in msgs[0]
