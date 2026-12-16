from datetime import date, datetime, timezone
from pathlib import Path

from openpyxl import Workbook, load_workbook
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


def _fallback(tmp_path: Path) -> LocalFallback:
    return LocalFallback(fallback_dir=tmp_path / "fallback", log_path=tmp_path / "db_fallback.log")


def test_connection_refused_is_db_unavailable():
    err = OperationalError("connect", {}, Exception("connection refused"))
    abort = OperationalError(
        "connect",
        {},
        Exception(
            "connection to server at \"127.0.0.1\", port 15432 failed: "
            "could not receive data from server: Software caused connection abort (0x00002745/10053)"
        ),
    )
    assert is_db_unavailable(err) is True
    assert is_db_unavailable(abort) is True
    assert is_db_unavailable(ValueError("bad strike")) is False


def test_statement_timeout_and_full_disk_are_not_outages():
    timeout = OperationalError("select", {}, Exception("canceling statement due to statement timeout"))
    disk = OperationalError("insert", {}, Exception("could not extend file: No space left on device"))
    generic = OperationalError("insert", {}, Exception("duplicate key value"))
    assert is_db_unavailable(timeout) is False
    assert is_db_unavailable(disk) is False
    assert is_db_unavailable(generic) is False


def test_queue_writes_excel_and_roundtrips(tmp_path: Path):
    fb = _fallback(tmp_path)
    snap = _snap()
    fb.queue_snapshot(snap)
    assert fb.pending_count() == 1
    assert fb.excel_path.exists()
    assert fb.csv_path.exists()
    wb = load_workbook(fb.excel_path)
    assert wb["snapshots"].max_row == 2
    assert wb["legs"].max_row == 2
    restored = record_to_snapshot(snapshot_to_record(snap))
    assert restored.legs[0].oi == 100
    assert restored.raw["blob"].startswith("x")
    assert restored.fallback_id
    log_text = (tmp_path / "db_fallback.log").read_text(encoding="utf-8")
    assert "DB DOWN" in log_text
    assert "saving snapshots to local fallback" in log_text


def test_flush_transfers_then_clears_excel(tmp_path: Path):
    fb = _fallback(tmp_path)
    fb.queue_snapshot(_snap())
    stored: list[OptionChainSnapshot] = []

    def insert(snap: OptionChainSnapshot) -> int:
        stored.append(snap)
        return 1

    moved = fb.flush(insert)
    assert moved == 1
    assert len(stored) == 1
    assert stored[0].underlying_ltp == 25010.0
    assert stored[0].fallback_id
    assert fb.pending_count() == 0
    assert not fb.excel_path.exists()
    log_text = (tmp_path / "db_fallback.log").read_text(encoding="utf-8")
    assert "DB UP" in log_text
    assert "cleared local fallback" in log_text


def test_flush_keeps_queue_while_db_still_down(tmp_path: Path):
    fb = _fallback(tmp_path)
    fb.queue_snapshot(_snap())

    def insert(_snap: OptionChainSnapshot) -> int:
        raise OperationalError("connect", {}, Exception("connection refused"))

    moved = fb.flush(insert)
    assert moved == 0
    assert fb.pending_count() == 1
    assert fb.excel_path.exists()


def test_same_timestamp_snapshots_both_replay(tmp_path: Path):
    fb = _fallback(tmp_path)
    snap = _snap()
    fb.queue_snapshot(snap)
    fb.queue_snapshot(snap)
    inserted: list[str] = []
    stored: set[str] = set()

    def insert(item: OptionChainSnapshot) -> int:
        assert item.fallback_id
        inserted.append(item.fallback_id)
        stored.add(item.fallback_id)
        return len(inserted)

    def already(item: OptionChainSnapshot) -> bool:
        return bool(item.fallback_id and item.fallback_id in stored)

    moved = fb.flush(insert, already_stored=already)
    assert moved == 2
    assert len(set(inserted)) == 2
    assert fb.pending_count() == 0


def test_crash_after_commit_does_not_insert_twice(tmp_path: Path, monkeypatch):
    fb = _fallback(tmp_path)
    fb.queue_snapshot(_snap())
    inserts: list[str] = []
    stored: set[str] = set()
    state = {"fail_delete": True}
    original_unlink = Path.unlink

    def insert(item: OptionChainSnapshot) -> int:
        assert item.fallback_id
        inserts.append(item.fallback_id)
        stored.add(item.fallback_id)
        return 1

    def already(item: OptionChainSnapshot) -> bool:
        return bool(item.fallback_id and item.fallback_id in stored)

    def flaky_unlink(self: Path, missing_ok: bool = False):
        if state["fail_delete"] and self.suffix == ".json" and self.parent == fb.queue_dir:
            state["fail_delete"] = False
            raise OSError("simulated crash before queue file delete")
        return original_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    try:
        fb.flush(insert, already_stored=already)
    except OSError:
        pass
    assert fb.pending_count() == 1
    moved = fb.flush(insert, already_stored=already)
    assert moved == 1
    assert len(inserts) == 1
    assert fb.pending_count() == 0


def test_bad_queue_file_moves_aside_and_replay_continues(tmp_path: Path):
    fb = _fallback(tmp_path)
    fb.queue_snapshot(_snap())
    bad = fb.queue_dir / "000_corrupt.json"
    bad.write_text("{not-json", encoding="utf-8")
    stored: list[OptionChainSnapshot] = []

    moved = fb.flush(lambda item: stored.append(item) or 1)
    assert moved == 1
    assert len(stored) == 1
    assert fb.pending_count() == 0
    assert (fb.failed_dir / "000_corrupt.json").exists()


def test_replay_error_moves_file_and_keeps_going(tmp_path: Path):
    fb = _fallback(tmp_path)
    fb.queue_snapshot(_snap())
    fb.queue_snapshot(_snap())
    calls = {"n": 0}

    def insert(_item: OptionChainSnapshot) -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("schema mismatch")
        return calls["n"]

    moved = fb.flush(insert)
    assert calls["n"] == 2
    assert moved == 1
    assert fb.pending_count() == 0
    assert len(list(fb.failed_dir.glob("*.json"))) == 1


def test_locked_excel_still_keeps_json(tmp_path: Path, monkeypatch):
    fb = _fallback(tmp_path)

    def locked_save(self, filename):
        Path(filename).write_bytes(b"partial")
        raise PermissionError("workbook is open")

    monkeypatch.setattr(Workbook, "save", locked_save)
    path = fb.queue_snapshot(_snap())
    assert path.exists()
    assert fb.pending_count() == 1
    leftovers = list(fb.fallback_dir.glob("*.tmp")) + list(fb.fallback_dir.glob("*.xlsx.tmp"))
    assert leftovers == []


def test_flush_replays_at_most_batch_limit(tmp_path: Path):
    fb = _fallback(tmp_path)
    for _ in range(10):
        fb.queue_snapshot(_snap())
    stored: list[OptionChainSnapshot] = []
    moved = fb.flush(lambda item: stored.append(item) or 1, limit=8)
    assert moved == 8
    assert fb.pending_count() == 2
    moved_again = fb.flush(lambda item: stored.append(item) or 1, limit=8)
    assert moved_again == 2
    assert fb.pending_count() == 0


def test_outage_window_survives_restart(tmp_path: Path):
    fb = _fallback(tmp_path)
    fb.queue_snapshot(_snap())
    started = fb._outage_started
    assert started is not None
    restarted = LocalFallback(fallback_dir=fb.fallback_dir, log_path=fb.log_path)
    assert restarted._outage_open is True
    assert restarted._outage_started == started
    assert restarted.pending_count() == 1


def test_excel_is_not_rebuilt_on_every_queue(tmp_path: Path, monkeypatch):
    fb = _fallback(tmp_path)
    calls = {"n": 0}
    original = fb._rewrite_excel

    def counted():
        calls["n"] += 1
        return original()

    monkeypatch.setattr(fb, "_rewrite_excel", counted)
    for _ in range(5):
        fb.queue_snapshot(_snap())
    assert calls["n"] == 1
    assert fb.csv_path.exists()
    rows = fb.csv_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(rows) == 6
