from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from fo_scanner.providers.dhan_adapter import ChainLeg, NIFTY, OptionChainSnapshot
from fo_scanner.recorder.store import ChainStore


def _leg(strike: float, opt: str, oi: int) -> ChainLeg:
    return ChainLeg(
        strike=strike,
        option_type=opt,
        security_id=1,
        last_price=10.0,
        bid=9.0,
        ask=11.0,
        bid_qty=1,
        ask_qty=1,
        volume=0,
        oi=oi,
        previous_oi=oi - 10,
        oi_change=10,
        previous_close_price=9.5,
        average_price=10.0,
        iv=None,
        delta=None,
        gamma=None,
        theta=None,
        vega=None,
    )


class _Result:
    def __init__(self, value):
        self._value = value

    def one(self):
        return (self._value,)

    def first(self):
        return (self._value,)


def test_insert_snapshot_batches_legs_and_uses_snapshot_time():
    store = ChainStore.__new__(ChainStore)
    store.settings = SimpleNamespace()
    store.schema = "test"

    executed: list[tuple[str, object]] = []
    next_id = {"n": 10}

    def execute(stmt, params=None):
        sql = str(stmt)
        executed.append((sql, params))
        if "RETURNING id" in sql and "raw_events" in sql:
            next_id["n"] += 1
            return _Result(next_id["n"])
        if "RETURNING id" in sql and "chain_snapshots" in sql:
            return _Result(42)
        return _Result(None)

    conn = MagicMock()
    conn.execute.side_effect = execute

    snap = OptionChainSnapshot(
        underlying=NIFTY,
        expiry=date(2026, 12, 15),
        underlying_ltp=25000.0,
        legs=(_leg(25000, "CE", 100), _leg(25000, "PE", 80)),
        raw={"ok": True},
        received_at=datetime(2026, 12, 9, 6, 30, tzinfo=timezone.utc),  # 12:00 IST
        price_obs_at=None,
        oi_obs_at=None,
        greeks_obs_at=None,
    )
    sid = store.insert_snapshot(conn, snap)
    assert sid == 42

    snap_inserts = [p for sql, p in executed if "INSERT INTO test.chain_snapshots" in sql]
    assert len(snap_inserts) == 1
    assert snap_inserts[0]["spot_stale"] is False
    assert snap_inserts[0]["in_settlement_window"] is False
    assert snap_inserts[0]["fallback_id"] is None

    leg_inserts = [p for sql, p in executed if "INSERT INTO test.chain_legs" in sql]
    assert len(leg_inserts) == 1
    assert isinstance(leg_inserts[0], list)
    assert len(leg_inserts[0]) == 2
    assert leg_inserts[0][0]["previous_oi"] == 90
    assert leg_inserts[0][0]["oi_change"] == 10


def test_insert_snapshot_marks_spot_stale_from_received_at():
    store = ChainStore.__new__(ChainStore)
    store.settings = SimpleNamespace()
    store.schema = "test"
    executed: list[tuple[str, object]] = []

    def execute(stmt, params=None):
        sql = str(stmt)
        executed.append((sql, params))
        if "RETURNING id" in sql and "raw_events" in sql:
            return _Result(1)
        if "RETURNING id" in sql and "chain_snapshots" in sql:
            return _Result(7)
        return _Result(None)

    conn = MagicMock()
    conn.execute.side_effect = execute
    snap = OptionChainSnapshot(
        underlying=NIFTY,
        expiry=date(2026, 12, 9),
        underlying_ltp=25000.0,
        legs=(_leg(25000, "CE", 100), _leg(25000, "PE", 80)),
        raw={},
        received_at=datetime(2026, 12, 9, 10, 5, tzinfo=timezone.utc),  # 15:35 IST
        price_obs_at=None,
        oi_obs_at=None,
        greeks_obs_at=None,
    )
    store.insert_snapshot(conn, snap)
    snap_inserts = [p for sql, p in executed if "INSERT INTO test.chain_snapshots" in sql]
    assert snap_inserts[0]["spot_stale"] is True
    assert snap_inserts[0]["in_settlement_window"] is False
