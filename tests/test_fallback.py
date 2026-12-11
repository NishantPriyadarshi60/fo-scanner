from datetime import date, datetime, timezone
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy.exc import OperationalError

from fo_scanner.providers.dhan_adapter import ChainLeg, NIFTY, OptionChainSnapshot
from fo_scanner.recorder.fallback import LocalFallback, is_db_unavailable, record_to_snapshot, snapshot_to_record


def _snap() -> OptionChainSnapshot:
    leg = ChainLeg(
        strike=25000,
        option_type="CE",
        security_id=1,
        last_price=10.0,
        bid=9.0,
        ask=11.0,
        bid_qty=1,
        ask_qty=1,
        volume=5,
        oi=100,
        previous_oi=90,
        oi_change=10,
        previous_close_price=9.5,
        average_price=10.0,
        iv=12.0,
        delta=0.5,
        gamma=0.1,
        theta=-1.0,
        vega=2.0,
    )
    return OptionChainSnapshot(
        underlying=NIFTY,
        expiry=date(2026, 12, 15),
        underlying_ltp=25010.0,
        legs=(leg,),
        raw={"status": "success", "blob": "x" * 40000},
        received_at=datetime(2026, 12, 11, 4, 30, tzinfo=timezone.utc),
        price_obs_at=None,
        oi_obs_at=None,
        greeks_obs_at=None,
    )


def test_connection_refused_is_db_unavailable():
    err = OperationalError("connect", {}, Exception("connection refused"))
    assert is_db_unavailable(err) is True
    assert is_db_unavailable(ValueError("bad strike")) is False


def test_queue_writes_excel_and_roundtrips(tmp_path: Path):
    fb = LocalFallback(fallback_dir=tmp_path / "fallback", log_path=tmp_path / "db_fallback.log")
    snap = _snap()
    fb.queue_snapshot(snap)
    assert fb.pending_count() == 1
    assert fb.excel_path.exists()
    wb = load_workbook(fb.excel_path)
    assert wb["snapshots"].max_row == 2
    assert wb["legs"].max_row == 2
    restored = record_to_snapshot(snapshot_to_record(snap))
    assert restored.legs[0].oi == 100
    assert restored.raw["blob"].startswith("x")
    log_text = (tmp_path / "db_fallback.log").read_text(encoding="utf-8")
    assert "DB DOWN" in log_text
    assert "saving snapshots to local Excel fallback" in log_text


def test_flush_transfers_then_clears_excel(tmp_path: Path):
    fb = LocalFallback(fallback_dir=tmp_path / "fallback", log_path=tmp_path / "db_fallback.log")
    fb.queue_snapshot(_snap())
    stored: list[OptionChainSnapshot] = []

    def insert(snap: OptionChainSnapshot) -> int:
        stored.append(snap)
        return 1

    moved = fb.flush(insert)
    assert moved == 1
    assert len(stored) == 1
    assert stored[0].underlying_ltp == 25010.0
    assert fb.pending_count() == 0
    assert not fb.excel_path.exists()
    log_text = (tmp_path / "db_fallback.log").read_text(encoding="utf-8")
    assert "DB UP" in log_text
    assert "cleared local Excel fallback" in log_text


def test_flush_keeps_queue_while_db_still_down(tmp_path: Path):
    fb = LocalFallback(fallback_dir=tmp_path / "fallback", log_path=tmp_path / "db_fallback.log")
    fb.queue_snapshot(_snap())

    def insert(_snap: OptionChainSnapshot) -> int:
        raise OperationalError("connect", {}, Exception("connection refused"))

    moved = fb.flush(insert)
    assert moved == 0
    assert fb.pending_count() == 1
    assert fb.excel_path.exists()
