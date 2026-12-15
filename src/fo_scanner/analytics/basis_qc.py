"""Synthetic-futures basis as a *recorder data-quality check* (not a signal).

basis = synthetic F − underlying spot for the same snapshot. Large or sudden
changes usually mean a recording problem (stale spot, thin/crossed ATM quotes,
wrong expiry, missed fields) rather than market information.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from statistics import median
from typing import Sequence

from fo_scanner.market_calendar import as_ist

LEVELS = ("ok", "warn", "alert")


@dataclass(frozen=True)
class BasisPoint:
    received_at: datetime
    synthetic_f: float | None
    underlying_ltp: float | None
    spot_stale: bool | None


@dataclass(frozen=True)
class BasisQcConfig:
    rolling: int = 10
    min_history: int = 5
    jump_abs_floor: float = 15.0  # index points
    jump_mad_k: float = 6.0
    # Without days-to-expiry: flat thresholds on |basis| as % of spot.
    warn_basis_pct: float = 0.6
    alert_basis_pct: float = 1.5
    # With days-to-expiry: carry-adjusted check on the annualised basis
    # (basis% × 365 / days). Ignored while |basis| is below min_abs_pct.
    min_abs_pct: float = 0.15
    warn_annual_range: tuple[float, float] = (-3.0, 14.0)
    alert_annual_range: tuple[float, float] = (-10.0, 25.0)
    min_days: float = 0.25
    warn_missing_ratio: float = 0.2


@dataclass
class _Acc:
    status: str = "ok"
    reasons: list[dict] = field(default_factory=list)

    def add(self, level: str, code: str, message: str) -> None:
        self.reasons.append({"level": level, "code": code, "message": message})
        if LEVELS.index(level) > LEVELS.index(self.status):
            self.status = level


def _basis(p: BasisPoint) -> float | None:
    if p.synthetic_f is None or p.underlying_ltp is None:
        return None
    return p.synthetic_f - p.underlying_ltp


def evaluate_basis_qc(
    points: Sequence[BasisPoint],
    config: BasisQcConfig | None = None,
    *,
    days_to_expiry: float | None = None,
) -> dict:
    cfg = config or BasisQcConfig()
    acc = _Acc()
    series: list[dict] = []
    history: list[float] = []
    anomalies: list[dict] = []
    missing_f = 0

    for p in points:
        b = _basis(p)
        pct = (b / p.underlying_ltp * 100.0) if (b is not None and p.underlying_ltp) else None
        med = median(history[-cfg.rolling:]) if len(history) >= cfg.min_history else None
        jump = False
        threshold = None
        if b is not None and med is not None:
            recent = history[-cfg.rolling:]
            mad = median(abs(x - med) for x in recent)
            threshold = max(cfg.jump_abs_floor, cfg.jump_mad_k * 1.4826 * mad)
            jump = abs(b - med) > threshold
        if p.synthetic_f is None:
            missing_f += 1
        row = {
            "received_at": as_ist(p.received_at).isoformat(),
            "basis": None if b is None else round(b, 4),
            "basis_pct": None if pct is None else round(pct, 4),
            "rolling_median": None if med is None else round(med, 4),
            "spot_stale": bool(p.spot_stale),
            "synthetic_f_missing": p.synthetic_f is None,
            "jump": jump and not p.spot_stale,
        }
        series.append(row)
        if jump and not p.spot_stale:
            anomalies.append(
                {
                    "received_at": row["received_at"],
                    "basis": row["basis"],
                    "rolling_median": row["rolling_median"],
                    "threshold": round(threshold, 4) if threshold is not None else None,
                }
            )
        # Stale-spot points would pollute the baseline; keep them out of history.
        if b is not None and not p.spot_stale:
            history.append(b)

    latest = points[-1] if points else None
    if latest is None:
        acc.add("warn", "no_data", "No snapshots in the selected window")
    else:
        lb = _basis(latest)
        if latest.synthetic_f is None:
            acc.add(
                "alert",
                "synthetic_f_missing",
                "Synthetic F missing on the latest snapshot (no valid ATM bid/ask pairs recorded)",
            )
        if latest.underlying_ltp is None:
            acc.add("alert", "spot_missing", "Underlying spot missing on the latest snapshot")
        if latest.spot_stale:
            acc.add(
                "warn",
                "spot_stale",
                "Spot flagged stale (15:30–15:45 IST): cash index is not trading, basis is not meaningful",
            )
        if lb is not None and latest.underlying_ltp and not latest.spot_stale:
            _check_level(acc, cfg, lb, latest.underlying_ltp, days_to_expiry)
        if series and series[-1]["jump"]:
            acc.add(
                "alert",
                "basis_jump_latest",
                f"Sudden basis jump on latest snapshot: {series[-1]['basis']:+.2f} vs rolling median "
                f"{series[-1]['rolling_median']:+.2f}",
            )
        older = [a for a in anomalies if a["received_at"] != series[-1]["received_at"]]
        if older:
            acc.add(
                "warn",
                "basis_jumps_in_window",
                f"{len(older)} earlier basis jump(s) vs rolling median in this window",
            )
        ratio = missing_f / len(points)
        if ratio >= cfg.warn_missing_ratio and latest.synthetic_f is not None:
            acc.add(
                "warn",
                "synthetic_f_gaps",
                f"Synthetic F missing on {missing_f}/{len(points)} snapshots in window",
            )

    valid = [r["basis"] for r in series if r["basis"] is not None]
    annual = None
    if latest is not None and days_to_expiry is not None:
        lb = _basis(latest)
        if lb is not None and latest.underlying_ltp:
            annual = round(lb / latest.underlying_ltp * 100.0 * 365.0 / max(days_to_expiry, cfg.min_days), 4)
    return {
        "purpose": "recorder data-quality check — not a trading signal",
        "status": acc.status,
        "reasons": acc.reasons,
        "latest": series[-1] if series else None,
        "stats": {
            "points": len(series),
            "valid_points": len(valid),
            "missing_synthetic_f": missing_f,
            "stale_points": sum(1 for r in series if r["spot_stale"]),
            "anomalies": len(anomalies),
            "basis_min": min(valid) if valid else None,
            "basis_max": max(valid) if valid else None,
            "basis_median": round(median(valid), 4) if valid else None,
            "days_to_expiry": None if days_to_expiry is None else round(days_to_expiry, 3),
            "annualised_basis_pct": annual,
        },
        "anomalies": anomalies,
        "series": series,
    }


def _check_level(acc: _Acc, cfg: BasisQcConfig, basis: float, spot: float, days: float | None) -> None:
    pct = basis / spot * 100.0
    if days is None:
        if abs(pct) >= cfg.alert_basis_pct:
            acc.add("alert", "extreme_basis", f"Extreme basis {basis:+.2f} pts ({pct:+.2f}% of spot)")
        elif abs(pct) >= cfg.warn_basis_pct:
            acc.add("warn", "wide_basis", f"Wide basis {basis:+.2f} pts ({pct:+.2f}% of spot)")
        return
    if abs(pct) < cfg.min_abs_pct:
        return
    annual = pct * 365.0 / max(days, cfg.min_days)
    lo_a, hi_a = cfg.alert_annual_range
    lo_w, hi_w = cfg.warn_annual_range
    msg = (
        f"basis {basis:+.2f} pts ({pct:+.2f}% of spot, {annual:+.1f}% annualised "
        f"over {days:.1f} days) is outside the usual cost-of-carry range"
    )
    if annual < lo_a or annual > hi_a:
        acc.add("alert", "extreme_basis", "Extreme " + msg)
    elif annual < lo_w or annual > hi_w:
        acc.add("warn", "wide_basis", "Wide " + msg)
