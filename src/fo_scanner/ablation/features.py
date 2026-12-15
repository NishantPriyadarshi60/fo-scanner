"""Stage A features + numeric label (docs/OI_ABLATION_TEST.md).

Label: forward log return (bps) of the futures close over `horizon` minutes (falls
back to rollingoption `spot` when no futures bars are supplied — reported).

M0 price-only: ret_w, ret_1, rv_w + controls tod, tod², dte.
M1 futures OI: fut_doi_pct over w and fut_doi_pct × ret_w (not a buildup vote).
M2 option OI: oi_imb (near-ATM ΔOI put − call, normalized by band OI), resid_imb
   (premium move unexplained by δΔS + ½γΔS² + θΔt with *baseline* Greeks, puts −
   calls, ΔOI-weighted over contracts that added OI), div_skew (ΔIV puts − calls).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Sequence

from fo_scanner.ablation.calendar import (
    approx_weekly_expiry,
    days_to_expiry,
    in_settlement_window,
    regime_tags,
)
from fo_scanner.ablation.dataset import BarSnapshot

M0_FEATURES = ("ret_w", "ret_1", "rv_w", "tod", "tod2", "dte")
M1_FEATURES = ("fut_doi_pct", "fut_doi_x_ret")
M2_FEATURES = ("oi_imb", "resid_imb", "div_skew")
SESSION_START = time(9, 15)


@dataclass
class Sample:
    day: date
    ts: datetime
    minute: int  # minutes since 09:15
    y: float
    x: dict[str, float]
    regime: dict[str, str] = field(default_factory=dict)
    label_source: str = "futures"


@dataclass
class FeatureStats:
    candidates: int = 0
    no_label: int = 0
    no_history: int = 0
    settlement_excluded: int = 0
    no_option_band: int = 0
    no_futures_oi: int = 0
    kept: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def bs_greeks(s: float, k: float, t_years: float, vol: float, call: bool) -> tuple[float, float, float] | None:
    """(delta, gamma, theta per year) — Black–Scholes, r = 0. None if inputs unusable."""
    if s <= 0 or k <= 0 or t_years <= 0 or vol <= 0:
        return None
    sd = vol * math.sqrt(t_years)
    d1 = (math.log(s / k) + 0.5 * sd * sd) / sd
    delta = _ncdf(d1) if call else _ncdf(d1) - 1
    gamma = _npdf(d1) / (s * sd)
    theta = -s * _npdf(d1) * vol / (2 * math.sqrt(t_years))
    return delta, gamma, theta


def _price(s: BarSnapshot, prefer_futures: bool) -> float | None:
    if prefer_futures and s.fut_close:
        return s.fut_close
    return s.spot


def _band(snap: BarSnapshot, band: int) -> list[float]:
    strikes = sorted({k for (k, _) in snap.legs})
    if not strikes or snap.spot is None:
        return []
    i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - snap.spot))
    return strikes[max(0, i - band): i + band + 1]


def option_features(prev: BarSnapshot, cur: BarSnapshot, band: int, expiry: date) -> dict[str, float] | None:
    strikes = _band(prev, band)
    if not strikes or prev.spot is None or cur.spot is None:
        return None
    d_oi = {"CE": 0.0, "PE": 0.0}
    base_oi = 0.0
    resid = {"CE": [0.0, 0.0], "PE": [0.0, 0.0]}  # weighted sum, weight
    div = {"CE": [], "PE": []}
    t_years = max(days_to_expiry(prev.ts, expiry), 1e-3) / 365.0
    dt_years = (cur.ts - prev.ts).total_seconds() / (365.0 * 86400.0)
    ds = cur.spot - prev.spot
    n_pairs = 0
    for k in strikes:
        for side in ("CE", "PE"):
            a, b = prev.legs.get((k, side)), cur.legs.get((k, side))
            if a is None or b is None or a.oi is None or b.oi is None:
                continue
            n_pairs += 1
            delta_oi = b.oi - a.oi
            d_oi[side] += delta_oi
            base_oi += a.oi
            if a.iv is not None and b.iv is not None and a.iv > 0 and b.iv > 0:
                div[side].append(b.iv - a.iv)
            if delta_oi > 0 and a.close and b.close is not None and a.iv:
                g = bs_greeks(prev.spot, k, t_years, a.iv / 100.0, side == "CE")
                if g:
                    delta, gamma, theta = g
                    pred = delta * ds + 0.5 * gamma * ds * ds + theta * dt_years
                    r = (b.close - a.close - pred) / a.close
                    resid[side][0] += r * delta_oi
                    resid[side][1] += delta_oi
    if n_pairs == 0 or base_oi <= 0:
        return None

    def wavg(side):
        s, w = resid[side]
        return s / w if w > 0 else 0.0

    def mean(x):
        return sum(x) / len(x) if x else 0.0

    return {
        "oi_imb": (d_oi["PE"] - d_oi["CE"]) / base_oi * 100.0,
        "resid_imb": (wavg("PE") - wavg("CE")) * 100.0,
        "div_skew": mean(div["PE"]) - mean(div["CE"]),
    }


def build_samples(
    days: dict[date, list[BarSnapshot]],
    *,
    window: int,
    horizon: int,
    band: int = 5,
    step: int | None = None,
    expiry_overrides: set[date] | None = None,
) -> tuple[list[Sample], FeatureStats, dict]:
    step = step or horizon
    st = FeatureStats()
    any_fut_close = any(s.fut_close for snaps in days.values() for s in snaps)
    any_fut_oi = any(s.fut_oi for snaps in days.values() for s in snaps)
    out: list[Sample] = []
    for d in sorted(days):
        snaps = days[d]
        by_ts = {s.ts: s for s in snaps}
        expiry = approx_weekly_expiry(d, expiry_overrides)
        start = datetime.combine(d, SESSION_START, tzinfo=snaps[0].ts.tzinfo)
        for s in snaps:
            minute = int((s.ts - start).total_seconds() // 60)
            if minute < window or minute % step:
                continue
            st.candidates += 1
            fwd = by_ts.get(s.ts + timedelta(minutes=horizon))
            back = by_ts.get(s.ts - timedelta(minutes=window))
            one = by_ts.get(s.ts - timedelta(minutes=1))
            if fwd is None:
                st.no_label += 1
                continue
            if back is None or one is None:
                st.no_history += 1
                continue
            if in_settlement_window(s.ts, expiry) or in_settlement_window(fwd.ts, expiry):
                st.settlement_excluded += 1
                continue
            p0, p1, pb, p_1 = (_price(x, any_fut_close) for x in (s, fwd, back, one))
            if not all(v and v > 0 for v in (p0, p1, pb, p_1)):
                st.no_label += 1
                continue
            path = [by_ts.get(s.ts - timedelta(minutes=i)) for i in range(window, -1, -1)]
            prices = [_price(x, any_fut_close) for x in path if x is not None]
            rets = [math.log(b / a) * 1e4 for a, b in zip(prices, prices[1:]) if a and b]
            ret_w = math.log(p0 / pb) * 1e4
            x = {
                "ret_w": ret_w,
                "ret_1": math.log(p0 / p_1) * 1e4,
                "rv_w": math.sqrt(sum(r * r for r in rets)) if rets else 0.0,
                "tod": minute / 375.0,
                "tod2": (minute / 375.0) ** 2,
                "dte": days_to_expiry(s.ts, expiry),
            }
            if any_fut_oi:
                if not (s.fut_oi and back.fut_oi):
                    st.no_futures_oi += 1
                    continue
                doi = (s.fut_oi - back.fut_oi) / back.fut_oi * 100.0
                x["fut_doi_pct"] = doi
                x["fut_doi_x_ret"] = doi * ret_w
            of = option_features(back, s, band, expiry)
            if of is None:
                st.no_option_band += 1
                continue
            x.update(of)
            out.append(
                Sample(d, s.ts, minute, math.log(p1 / p0) * 1e4, x, regime_tags(d),
                       "futures" if any_fut_close else "spot")
            )
            st.kept += 1
    info = {
        "label_source": "futures_close" if any_fut_close else "spot (no futures bars supplied)",
        "futures_oi_available": bool(any_fut_oi),
        "window": window,
        "horizon": horizon,
        "band": band,
        "step": step,
    }
    return out, st, info
