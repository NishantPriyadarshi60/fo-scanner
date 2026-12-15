from datetime import date, datetime, timedelta

import pytest

from fo_scanner.insights.models import LegRow, SnapshotRow, Target, WallRow
from fo_scanner.insights.service import InsightsError, InsightsService
from fo_scanner.market_calendar import IST

T0 = datetime(2026, 12, 11, 9, 15, tzinfo=IST)
EXP = date(2026, 12, 15)


class FakeSource:
    mode = "fake"

    def __init__(self, snaps=None, legs=None, walls=None):
        self.snaps = snaps or []
        self._legs = legs or {}
        self._walls = walls or {}
        self.calls = []

    def targets(self):
        return [Target("NIFTY", EXP, self.snaps[-1].received_at if self.snaps else None, len(self.snaps))]

    def session_snapshots(self, u, e):
        self.calls.append(("session", u, e))
        return list(self.snaps) if (u, e) == ("NIFTY", EXP) else []

    def legs(self, sid):
        return list(self._legs.get(sid, []))

    def atm_legs(self, ids):
        return {i: [l for l in self._legs.get(i, []) if l.strike == 25900] for i in ids}

    def walls(self, sid):
        return list(self._walls.get(sid, []))


def snap(i, minutes, mp=25900.0, f=25920.0, spot=25900.0, pcr=0.9, tied=False):
    return SnapshotRow(i, T0 + timedelta(minutes=minutes), spot, f, 25900.0, None if f is None else f - spot,
                       False, pcr, False, mp, tied)


def chain(sid, ce_price, ce_oi, pe_price, pe_oi):
    out = []
    for k in (25800, 25850, 25900, 25950, 26000):
        out.append(LegRow(sid, k, "CE", ce_price, ce_price - 0.5, ce_price + 0.5, ce_oi, 12.0))
        out.append(LegRow(sid, k, "PE", pe_price, pe_price - 0.5, pe_price + 0.5, pe_oi, 13.0))
    return out


@pytest.fixture
def svc():
    snaps = [snap(1, 0, mp=25900, pcr=0.8), snap(2, 10, mp=25950, pcr=0.85), snap(3, 20, mp=25950, pcr=0.95)]
    legs = {1: chain(1, 100, 1000, 100, 1000), 2: chain(2, 105, 1100, 95, 1100), 3: chain(3, 110, 1200, 90, 1300)}
    walls = {3: [WallRow("CE", r, 26000 + 50 * r, 5000 - r) for r in (1, 2, 3, 4)] + [WallRow("PE", 1, 25800, 7000)]}
    return InsightsService(FakeSource(snaps, legs, walls))


def test_meta(svc):
    m = svc.meta()
    assert m["mode"] == "fake"
    assert m["windows"] == ["15m", "30m", "60m", "2h", "session"]
    assert m["underlyings"][0]["expiries"][0]["expiry"] == "2026-12-15"


def test_buildup_partial_window_and_counts(svc):
    out = svc.buildup("nifty", "2026-12-15", "60m", band=1)
    w = out["window"]
    assert w["partial"] is True and w["elapsed_minutes"] == 20.0
    assert out["counts"]["CE"]["long_buildup"] == 5
    assert out["counts"]["PE"]["short_buildup"] == 5
    assert {r["strike"] for r in out["rows"]} == {25850, 25900, 25950}
    assert out["band_counts"]["total"]["long_buildup"] == 3
    assert out["reference_snapshot_id"] == 1


def test_buildup_full_window(svc):
    out = svc.buildup("NIFTY", "2026-12-15", "15m")
    assert out["window"]["partial"] is False
    assert out["reference_snapshot_id"] == 1  # 09:35 − 15m = 09:20 → 09:15 snapshot


def test_oi_structure(svc):
    out = svc.oi_structure("NIFTY", "2026-12-15", "session")
    assert [w["rank"] for w in out["walls"]["CE"]] == [1, 2, 3]  # rank 4 dropped
    assert out["walls"]["PE"][0]["strike"] == 25800
    assert out["pcr_full"] == 0.95 and out["pcr_change"] == pytest.approx(0.15)
    s = out["max_pain"]["summary"]
    assert s["drift"] == 50 and s["shift_count"] == 1
    assert len(out["pcr_series"]) == 3


def test_straddle(svc):
    out = svc.straddle("NIFTY", "2026-12-15", "session")
    assert out["summary"]["valid_points"] == 3
    assert out["summary"]["latest"]["straddle"] == 200.0
    assert out["summary"]["latest"]["straddle_iv"] == 12.5


def test_basis_qc(svc):
    out = svc.basis_qc("NIFTY", "2026-12-15", "session")
    assert out["status"] == "ok"
    assert out["stats"]["days_to_expiry"] > 3
    assert "not a trading signal" in out["purpose"]


def test_dashboard_queries_snapshots_once(svc):
    out = svc.dashboard("NIFTY", "2026-12-15", "30m")
    assert set(out) == {"buildup", "oi", "straddle", "basis_qc"}
    assert len(svc.source.calls) == 1


def test_empty_db_everything_graceful():
    svc = InsightsService(FakeSource())
    for out in (
        svc.buildup("NIFTY", "2026-12-15", "15m"),
        svc.oi_structure("NIFTY", "2026-12-15", "15m"),
        svc.straddle("NIFTY", "2026-12-15", "15m"),
        svc.basis_qc("NIFTY", "2026-12-15", "15m"),
    ):
        assert out["has_data"] is False
    assert svc.basis_qc("NIFTY", "2026-12-15", "15m")["status"] == "warn"
    assert svc.oi_structure("NIFTY", "2026-12-15", "15m")["max_pain"]["summary"]["current"] is None


def test_tied_max_pain_flows_through():
    snaps = [snap(1, 0, mp=None, tied=True), snap(2, 5, mp=None)]
    out = InsightsService(FakeSource(snaps, {1: [], 2: []})).oi_structure("NIFTY", "2026-12-15", "session")
    s = out["max_pain"]["summary"]
    assert s["tied_points"] == 1 and s["missing_points"] == 1 and s["current"] is None


@pytest.mark.parametrize(
    "args",
    [(None, "2026-12-15", "15m"), ("NIFTY", None, "15m"), ("NIFTY", "15-12-2026", "15m"), ("NIFTY", "2026-12-15", "7m")],
)
def test_bad_params(svc, args):
    with pytest.raises(InsightsError):
        svc.buildup(*args)


def test_bad_band(svc):
    with pytest.raises(InsightsError):
        svc.buildup("NIFTY", "2026-12-15", "15m", band="x")
