"""Combine a read-only ChainSource with the pure analytics into JSON payloads."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from fo_scanner.analytics.basis_qc import BasisPoint, evaluate_basis_qc
from fo_scanner.analytics.oi_drift import MaxPainPoint, summarize_max_pain_drift
from fo_scanner.analytics.straddle import QuoteLeg, StraddleInput, straddle_series
from fo_scanner.analytics.strike_buildup import (
    LegPoint,
    band_strikes,
    compute_strike_buildup,
)
from fo_scanner.analytics.windowing import (
    WINDOWS,
    UnknownWindowError,
    WindowResolution,
    parse_window,
    resolve_window,
)
from fo_scanner.insights.models import ChainSource, SnapshotRow
from fo_scanner.insights.postgres_source import order_targets_active_first
from fo_scanner.market_calendar import IST, as_ist, now_ist
from fo_scanner.orderflow.gex_engine import compute_gex_profile
from fo_scanner.orderflow.models import OrderflowBar1m, OrderflowEvent
from fo_scanner.orderflow.signal_engine import SignalEngine
from fo_scanner.orderflow.storage import DEFAULT_STATUS_PATH

MAX_SERIES_POINTS = 600


class InsightsError(ValueError):
    """Bad request parameters (maps to HTTP 400)."""


def _iso(dt: datetime | None) -> str | None:
    return as_ist(dt).isoformat() if dt else None


def _downsample(rows: list[SnapshotRow], limit: int = MAX_SERIES_POINTS) -> list[SnapshotRow]:
    if len(rows) <= limit:
        return rows
    step = len(rows) / float(limit)
    picked = [rows[int(i * step)] for i in range(limit)]
    if picked[-1] is not rows[-1]:
        picked[-1] = rows[-1]
    return picked


def _read_status_file(path: Path) -> dict[str, Any] | None:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return None


class InsightsService:
    def __init__(self, source: ChainSource, *, orderflow_status_path: Path | None = None):
        self.source = source
        self._orderflow_status_path = orderflow_status_path or DEFAULT_STATUS_PATH

    # ---- helpers -------------------------------------------------------
    def meta(self) -> dict[str, Any]:
        today = now_ist().date()
        targets = order_targets_active_first(self.source.targets(), today=today)
        grouped: dict[str, list[dict]] = {}
        for t in targets:
            grouped.setdefault(t.underlying, []).append(
                {
                    "expiry": t.expiry.isoformat(),
                    "expired": t.expiry < today,
                    "last_at": _iso(t.last_at),
                    "snapshots": t.snapshots,
                }
            )
        return {
            "mode": self.source.mode,
            "windows": list(WINDOWS),
            "underlyings": [
                {"underlying": u, "expiries": exps} for u, exps in sorted(grouped.items())
            ],
            "server_time": now_ist().isoformat(),
        }

    def _parse(self, underlying: str | None, expiry: str | None, window: str | None):
        if not underlying:
            raise InsightsError("underlying is required")
        if not expiry:
            raise InsightsError("expiry is required")
        try:
            exp = date.fromisoformat(expiry)
        except ValueError as exc:
            raise InsightsError(f"expiry must be YYYY-MM-DD, got {expiry!r}") from exc
        try:
            win = parse_window(window or "30m")
        except UnknownWindowError as exc:
            raise InsightsError(str(exc)) from exc
        return underlying.strip().upper(), exp, win

    def _load(self, underlying, expiry, window):
        u, e, w = self._parse(underlying, expiry, window)
        snaps = self.source.session_snapshots(u, e)
        res = resolve_window([s.received_at for s in snaps], w)
        return u, e, w, snaps, res

    @staticmethod
    def _header(u: str, e: date, w: str, snaps: list[SnapshotRow], res: WindowResolution | None) -> dict:
        latest = snaps[-1] if snaps else None
        age = None
        if latest is not None:
            age = round((now_ist() - as_ist(latest.received_at)).total_seconds(), 1)
        return {
            "underlying": u,
            "expiry": e.isoformat(),
            "window": res.as_dict() if res else {"window": w, "partial": True, "note": "no snapshots"},
            "has_data": latest is not None,
            "latest_snapshot_id": latest.id if latest else None,
            "latest_age_seconds": age,
            "latest_underlying_ltp": latest.underlying_ltp if latest else None,
            "latest_synthetic_f": latest.synthetic_f if latest else None,
            "in_settlement_window": bool(latest.in_settlement_window) if latest else None,
        }

    # ---- 1. buildup ----------------------------------------------------
    def buildup(self, underlying, expiry, window, band: int | str | None = 10, _ctx=None) -> dict:
        u, e, w, snaps, res = _ctx or self._load(underlying, expiry, window)
        out = self._header(u, e, w, snaps, res)
        try:
            n = int(band) if band not in (None, "") else 10
        except (TypeError, ValueError) as exc:
            raise InsightsError("band must be an integer") from exc
        n = max(0, min(n, 60))
        out["band"] = n
        if res is None:
            out.update(rows=[], counts=None, band_counts=None, atm_strike=None)
            return out
        latest = snaps[res.latest_index]
        ref = snaps[res.reference_index]
        cur_legs = self.source.legs(latest.id)
        ref_legs = self.source.legs(ref.id) if ref.id != latest.id else cur_legs
        result = compute_strike_buildup(
            [LegPoint(l.strike, l.option_type, l.last_price, l.oi) for l in ref_legs],
            [LegPoint(l.strike, l.option_type, l.last_price, l.oi) for l in cur_legs],
        )
        center = latest.atm_strike or latest.synthetic_f or latest.underlying_ltp
        keep = band_strikes([l.strike for l in cur_legs], center, n)
        rows = [r for r in result.rows if r.strike in keep]
        band_counts = {side: {k: 0 for k in result.counts["total"]} for side in ("total", "CE", "PE")}
        for r in rows:
            band_counts["total"][r.state.value] += 1
            band_counts[r.side][r.state.value] += 1
        out.update(
            atm_strike=latest.atm_strike,
            reference_snapshot_id=ref.id,
            rows=[r.as_dict() for r in rows],
            counts=result.counts,
            band_counts=band_counts,
            note="Conventional price–OI labels on option LTP; descriptive positioning, not direction.",
        )
        return out

    # ---- 2. walls / PCR / max-pain drift -----------------------------
    def oi_structure(self, underlying, expiry, window, _ctx=None) -> dict:
        u, e, w, snaps, res = _ctx or self._load(underlying, expiry, window)
        out = self._header(u, e, w, snaps, res)
        if res is None:
            out.update(walls={"CE": [], "PE": []}, pcr_full=None, pcr_series=[],
                       max_pain=summarize_max_pain_drift([]))
            return out
        latest = snaps[res.latest_index]
        walls = {"CE": [], "PE": []}
        for wrow in self.source.walls(latest.id):
            if wrow.side in walls and wrow.rank <= 3:
                walls[wrow.side].append({"rank": wrow.rank, "strike": wrow.strike, "oi": wrow.oi})
        for side in walls:
            walls[side].sort(key=lambda x: x["rank"])
        window_rows = _downsample(snaps[res.reference_index : res.latest_index + 1])
        drift = summarize_max_pain_drift(
            [
                MaxPainPoint(s.received_at, s.max_pain_strike, s.max_pain_tied, s.underlying_ltp, s.synthetic_f)
                for s in window_rows
            ]
        )
        pcr_series = [{"received_at": _iso(s.received_at), "pcr_full": s.pcr_full} for s in window_rows]
        ref_pcr = snaps[res.reference_index].pcr_full
        out.update(
            walls=walls,
            pcr_full=latest.pcr_full,
            pcr_change=(
                round(latest.pcr_full - ref_pcr, 4)
                if latest.pcr_full is not None and ref_pcr is not None
                else None
            ),
            pcr_series=pcr_series,
            max_pain=drift,
        )
        return out

    # ---- 3. straddle / IV / band --------------------------------------
    def straddle(self, underlying, expiry, window, _ctx=None) -> dict:
        u, e, w, snaps, res = _ctx or self._load(underlying, expiry, window)
        out = self._header(u, e, w, snaps, res)
        if res is None:
            out.update(straddle_series([]))
            return out
        window_rows = _downsample(snaps[res.reference_index : res.latest_index + 1])
        legs = self.source.atm_legs([s.id for s in window_rows])
        inputs = [
            StraddleInput(
                received_at=s.received_at,
                atm_strike=s.atm_strike,
                synthetic_f=s.synthetic_f,
                underlying_ltp=s.underlying_ltp,
                legs=tuple(
                    QuoteLeg(l.strike, l.option_type, l.bid, l.ask, l.last_price, l.iv)
                    for l in legs.get(s.id, [])
                ),
            )
            for s in window_rows
        ]
        out.update(straddle_series(inputs))
        out["note"] = "Expected-move band = anchor ± ATM straddle: market-implied range to expiry, not a forecast."
        return out

    # ---- 4. basis QC ---------------------------------------------------
    def basis_qc(self, underlying, expiry, window, _ctx=None) -> dict:
        u, e, w, snaps, res = _ctx or self._load(underlying, expiry, window)
        out = self._header(u, e, w, snaps, res)
        rows = snaps[res.reference_index : res.latest_index + 1] if res else []
        days = None
        if rows:
            expiry_close = datetime.combine(e, time(15, 30), tzinfo=IST)
            days = max((expiry_close - as_ist(rows[-1].received_at)).total_seconds() / 86400.0, 0.0)
        qc = evaluate_basis_qc(
            [BasisPoint(s.received_at, s.synthetic_f, s.underlying_ltp, s.spot_stale) for s in rows],
            days_to_expiry=days,
        )
        if len(qc["series"]) > MAX_SERIES_POINTS:
            step = len(qc["series"]) / float(MAX_SERIES_POINTS)
            thinned = [qc["series"][int(i * step)] for i in range(MAX_SERIES_POINTS)]
            thinned[-1] = qc["series"][-1]
            qc["series"] = thinned
        out.update(qc)
        return out

    def dashboard(self, underlying, expiry, window, band=10) -> dict:
        ctx = self._load(underlying, expiry, window)  # one snapshot query for all panels
        return {
            "buildup": self.buildup(underlying, expiry, window, band, _ctx=ctx),
            "oi": self.oi_structure(underlying, expiry, window, _ctx=ctx),
            "straddle": self.straddle(underlying, expiry, window, _ctx=ctx),
            "basis_qc": self.basis_qc(underlying, expiry, window, _ctx=ctx),
        }

    # ---- 5. unified GEX + Orderflow -----------------------------------
    def _signal_scorecard(self, underlying: str) -> dict[str, Any]:
        """Scorecard of graded orderflow signals; zeros when unavailable (demo mode, no table)."""
        from fo_scanner.orderflow.outcome_grader import empty_scorecard, summarize_signal_outcomes

        if getattr(self.source, "mode", "") == "demo":
            return empty_scorecard()
        try:
            from fo_scanner.orderflow.outcome_grader import load_signal_outcomes

            return summarize_signal_outcomes(load_signal_outcomes(symbol_prefix=underlying))
        except Exception:
            return empty_scorecard()

    def gex_orderflow(
        self,
        underlying: str | None = None,
        expiry: str | None = None,
        band: int | str | None = 15,
    ) -> dict[str, Any]:
        """Unified live Dealer GEX + NIFTY Futures Orderflow + Rule-Based Trade Indications."""
        u = (underlying or "NIFTY").strip().upper()
        try:
            strike_band = int(band) if band not in (None, "") else 15
        except (TypeError, ValueError) as exc:
            raise InsightsError("band must be an integer") from exc
        strike_band = max(5, min(strike_band, 40))

        today = now_ist().date()
        exp: date | None = None
        if expiry:
            try:
                exp = date.fromisoformat(expiry)
            except ValueError as exc:
                raise InsightsError(f"expiry must be YYYY-MM-DD, got {expiry!r}") from exc
        else:
            targets = order_targets_active_first(self.source.targets(), today=today)
            matching = [t for t in targets if t.underlying.upper() == u]
            if matching:
                exp = matching[0].expiry

        gex_profile = None
        gex_dict: dict[str, Any] | None = None
        if exp is not None:
            snaps = self.source.session_snapshots(u, exp)
            if snaps:
                latest = snaps[-1]
                spot = latest.underlying_ltp or latest.synthetic_f or latest.atm_strike
                if spot is not None and spot > 0:
                    legs = self.source.legs(latest.id)
                    gex_profile = compute_gex_profile(
                        legs,
                        spot=float(spot),
                        expiry=exp,
                        underlying=u,
                        as_of=latest.received_at,
                        max_pain_strike=latest.max_pain_strike,
                    )
                    gex_dict = gex_profile.to_dict(strike_band=strike_band)

        # Read-only orderflow telemetry (graceful offline fallback if collector hasn't run yet)
        of_fetcher = getattr(self.source, "latest_orderflow_state", None)
        if callable(of_fetcher):
            of_state = of_fetcher(u)
        else:
            of_state = {"bars": [], "events": [], "latest_depth": None, "signals": []}

        status_json = _read_status_file(self._orderflow_status_path)
        bars_raw = list(of_state.get("bars") or [])
        events_raw = list(of_state.get("events") or [])
        persisted_signals = list(of_state.get("signals") or [])
        latest_depth = of_state.get("latest_depth")

        # On-the-fly evaluation of latest bar + GEX profile so live indications appear immediately
        merged_signals: list[dict[str, Any]] = []
        seen_uids: set[str] = set()
        if gex_profile is not None and bars_raw:
            try:
                latest_bar = OrderflowBar1m.from_record(bars_raw[0])
                recent_evs = [OrderflowEvent.from_record(ev) for ev in events_raw]
                cvd_slope = None
                if len(bars_raw) >= 2:
                    cvd_slope = int(bars_raw[0].get("session_cvd", 0)) - int(bars_raw[-1].get("session_cvd", 0))
                live_sigs = SignalEngine().evaluate(
                    gex=gex_profile,
                    bar=latest_bar,
                    recent_events=recent_evs,
                    cvd_slope=cvd_slope,
                )
                for sig in live_sigs:
                    rec = sig.to_record()
                    rec["live_eval"] = True
                    merged_signals.append(rec)
                    seen_uids.add(sig.signal_uid)
            except Exception:
                pass

        for sig in persisted_signals:
            uid = str(sig.get("signal_uid") or "")
            if uid and uid in seen_uids:
                continue
            merged_signals.append(sig)
            if uid:
                seen_uids.add(uid)

        online = bool(
            (status_json and (status_json.get("market_feed_connected") or status_json.get("depth_feed_connected")))
            or bars_raw
        )

        return {
            "mode": self.source.mode,
            "underlying": u,
            "expiry": exp.isoformat() if exp else None,
            "expired": bool(exp < today) if exp else None,
            "server_time": now_ist().isoformat(),
            "scorecard": self._signal_scorecard(u),
            "gex": gex_dict,
            "orderflow": {
                "online": online,
                "status": status_json,
                "bars": bars_raw,
                "events": events_raw,
                "latest_depth": latest_depth,
            },
            "signals": merged_signals,
        }
