from datetime import datetime, timedelta

import pytest

from fo_scanner.analytics.windowing import UnknownWindowError, parse_window, resolve_window
from fo_scanner.market_calendar import IST


def _times(start: datetime, n: int, step_s: int = 60) -> list[datetime]:
    return [start + timedelta(seconds=i * step_s) for i in range(n)]


START = datetime(2026, 12, 11, 9, 15, tzinfo=IST)


def test_empty_history_returns_none():
    assert resolve_window([], "15m") is None


@pytest.mark.parametrize("raw,key", [("15m", "15m"), ("1h", "60m"), ("120m", "2h"), ("SESSION", "session")])
def test_parse_window_aliases(raw, key):
    assert parse_window(raw) == key


def test_unknown_window_rejected():
    with pytest.raises(UnknownWindowError):
        parse_window("5m")


def test_full_window_picks_snapshot_at_or_before_target():
    times = _times(START, 121)  # 2h of 1-min snapshots
    res = resolve_window(times, "30m")
    assert res.partial is False
    assert res.reference_at == times[-31]
    assert res.elapsed_minutes == pytest.approx(30.0)


def test_irregular_spacing_uses_last_snapshot_before_target():
    times = [START, START + timedelta(minutes=7), START + timedelta(minutes=29), START + timedelta(minutes=46)]
    res = resolve_window(times, "15m")  # target 10:01 − 15m = 09:46 → last at or before is 09:44
    assert res.reference_at == START + timedelta(minutes=29)
    assert res.elapsed_minutes == pytest.approx(17.0)
    assert res.partial is False


def test_partial_window_uses_earliest_same_day_snapshot():
    times = _times(START, 11)  # only 10 minutes of history
    res = resolve_window(times, "60m")
    assert res.partial is True
    assert res.reference_index == 0
    assert res.elapsed_minutes == pytest.approx(10.0)
    assert "10.0 min" in res.note


def test_session_window_ignores_previous_day():
    prev_day = _times(datetime(2026, 12, 10, 14, 0, tzinfo=IST), 30)
    today = _times(START, 20)
    res = resolve_window(prev_day + today, "session")
    assert res.reference_at == START
    assert res.partial is False
    # Fixed windows also never reach into the previous trading day.
    res2 = resolve_window(prev_day + today, "2h")
    assert res2.reference_at == START and res2.partial is True


def test_single_snapshot_is_partial_with_zero_elapsed():
    res = resolve_window([START], "session")
    assert res.partial is True
    assert res.elapsed_minutes == 0
    assert res.reference_index == res.latest_index


def test_utc_timestamps_grouped_by_ist_day():
    from datetime import timezone

    # 03:45 UTC = 09:15 IST same day; 18:40 UTC previous day = 00:10 IST today.
    t0 = datetime(2026, 12, 10, 18, 40, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 11, 3, 45, tzinfo=timezone.utc)
    res = resolve_window([t0, t1], "session")
    assert res.reference_at == t0  # same IST calendar day
