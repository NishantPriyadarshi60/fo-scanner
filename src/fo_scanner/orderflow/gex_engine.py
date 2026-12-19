"""Live Dealer GEX & Black-Scholes Zero-Gamma Flip Engine.

DhanHQ option-chain OI is ALREADY in underlying shares (exact multiples of NIFTY lot size 65).
NEVER multiply OI by lot size:
  Call GEX(K) = +gamma * oi_shares * S^2 * 0.01 / 1e7   (INR Cr per 1% spot move)
  Put  GEX(K) = -gamma * oi_shares * S^2 * 0.01 / 1e7   (INR Cr per 1% spot move)

Standard SpotGamma dealer convention: dealers long calls (+GEX), short puts (-GEX).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Mapping, Sequence

from fo_scanner.analytics.max_pain import OptionOiRow, compute_max_pain
from fo_scanner.market_calendar import IST, as_ist, now_ist

_SQRT_2PI = math.sqrt(2.0 * math.pi)
_MIN_T_YEARS = 1.0 / (365.0 * 24.0)  # 1-hour floor so 0DTE BS gamma stays finite
_RISK_FREE_RATE = 0.065  # ~6.5% India T-bill rate (negligible effect on short-dated gamma)


@dataclass(frozen=True)
class StrikeGex:
    strike: float
    call_gex_cr: float
    put_gex_cr: float
    net_gex_cr: float
    abs_gex_cr: float
    call_oi: int
    put_oi: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "strike": self.strike,
            "call_gex_cr": round(self.call_gex_cr, 2),
            "put_gex_cr": round(self.put_gex_cr, 2),
            "net_gex_cr": round(self.net_gex_cr, 2),
            "abs_gex_cr": round(self.abs_gex_cr, 2),
            "call_oi": self.call_oi,
            "put_oi": self.put_oi,
        }


@dataclass(frozen=True)
class GexProfile:
    underlying: str
    expiry: date
    as_of: datetime
    spot: float
    total_call_gex_cr: float
    total_put_gex_cr: float
    net_gex_cr: float
    zero_gamma_flip: float | None
    flip_method: str  # "black_scholes" | "profile_fallback" | "none"
    gex_regime: str  # "ABOVE_FLIP" | "BELOW_FLIP"
    call_gamma_wall: float | None
    put_gamma_wall: float | None
    call_oi_wall: float | None
    put_oi_wall: float | None
    max_pain_strike: float | None
    distance_to_flip_pts: float | None
    distance_to_put_gamma_wall_pts: float | None
    distance_to_call_gamma_wall_pts: float | None
    distance_to_put_oi_wall_pts: float | None
    distance_to_call_oi_wall_pts: float | None
    strikes: tuple[StrikeGex, ...]

    def to_dict(self, *, strike_band: int = 15) -> dict[str, Any]:
        """Serialize to JSON-safe dict; trims strikes to ±strike_band around spot if requested."""
        strikes = list(self.strikes)
        if strike_band > 0 and len(strikes) > strike_band * 2 + 1:
            atm_idx = min(range(len(strikes)), key=lambda i: abs(strikes[i].strike - self.spot))
            lo = max(0, atm_idx - strike_band)
            hi = min(len(strikes), atm_idx + strike_band + 1)
            strikes = strikes[lo:hi]
        return {
            "underlying": self.underlying,
            "expiry": self.expiry.isoformat(),
            "as_of": as_ist(self.as_of).isoformat(),
            "spot": round(self.spot, 2),
            "total_call_gex_cr": round(self.total_call_gex_cr, 2),
            "total_put_gex_cr": round(self.total_put_gex_cr, 2),
            "net_gex_cr": round(self.net_gex_cr, 2),
            "zero_gamma_flip": None if self.zero_gamma_flip is None else round(self.zero_gamma_flip, 2),
            "flip_method": self.flip_method,
            "gex_regime": self.gex_regime,
            "call_gamma_wall": self.call_gamma_wall,
            "put_gamma_wall": self.put_gamma_wall,
            "call_oi_wall": self.call_oi_wall,
            "put_oi_wall": self.put_oi_wall,
            "max_pain_strike": self.max_pain_strike,
            "distance_to_flip_pts": (
                None if self.distance_to_flip_pts is None else round(self.distance_to_flip_pts, 2)
            ),
            "distance_to_put_gamma_wall_pts": (
                None
                if self.distance_to_put_gamma_wall_pts is None
                else round(self.distance_to_put_gamma_wall_pts, 2)
            ),
            "distance_to_call_gamma_wall_pts": (
                None
                if self.distance_to_call_gamma_wall_pts is None
                else round(self.distance_to_call_gamma_wall_pts, 2)
            ),
            "distance_to_put_oi_wall_pts": (
                None
                if self.distance_to_put_oi_wall_pts is None
                else round(self.distance_to_put_oi_wall_pts, 2)
            ),
            "distance_to_call_oi_wall_pts": (
                None
                if self.distance_to_call_oi_wall_pts is None
                else round(self.distance_to_call_oi_wall_pts, 2)
            ),
            "strikes": [s.to_dict() for s in strikes],
        }


def _get(leg: Any, key: str, default: Any = None) -> Any:
    if isinstance(leg, Mapping):
        return leg.get(key, default)
    return getattr(leg, key, default)


def _pos_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _normalize_iv(raw_iv: float | None) -> float | None:
    """Convert Dhan IV (usually percentage like 13.5, sometimes decimal 0.135) to decimal sigma."""
    if raw_iv is None or raw_iv <= 0 or not math.isfinite(raw_iv):
        return None
    sigma = raw_iv / 100.0 if raw_iv > 1.5 else raw_iv
    if sigma < 0.01 or sigma > 3.0:
        return None
    return sigma


def bs_gamma(spot: float, strike: float, t_years: float, sigma: float, r: float = _RISK_FREE_RATE) -> float:
    """Black-Scholes option gamma (identical for European calls and puts)."""
    if spot <= 0 or strike <= 0 or t_years <= 0 or sigma <= 0:
        return 0.0
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    pdf = math.exp(-0.5 * d1 * d1) / _SQRT_2PI
    return pdf / (spot * sigma * sqrt_t)


def time_to_expiry_years(expiry: date, as_of: datetime) -> float:
    """Compute time to NSE 15:30 IST expiry in years, floored at 1 hour for 0DTE stability."""
    now = as_ist(as_of)
    exp_dt = datetime.combine(expiry, time(15, 30), tzinfo=IST)
    rem_sec = (exp_dt - now).total_seconds()
    return max(_MIN_T_YEARS, rem_sec / (365.0 * 86400.0))


def _compute_bs_zero_gamma_flip(
    spot: float,
    t_years: float,
    leg_inputs: list[tuple[float, str, float, float]],  # (strike, side, oi_shares, sigma)
    *,
    search_span_pts: float = 1000.0,
    step_pts: float = 25.0,
) -> float | None:
    """Find the Black-Scholes Net GEX zero crossing nearest to current spot."""
    if not leg_inputs or spot <= 0:
        return None

    min_k = min(k for k, _, _, _ in leg_inputs)
    max_k = max(k for k, _, _, _ in leg_inputs)
    lo = max(min_k * 0.9, spot - search_span_pts)
    hi = min(max_k * 1.1, spot + search_span_pts)
    if lo >= hi:
        return None

    def net_gex_at(s: float) -> float:
        factor = (s * s) * 0.01 / 1e7
        total = 0.0
        for k, side, oi, sigma in leg_inputs:
            g = bs_gamma(s, k, t_years, sigma)
            val = g * oi * factor
            total += val if side == "CE" else -val
        return total

    n_steps = max(2, int(round((hi - lo) / step_pts)))
    grid_s = [lo + i * (hi - lo) / n_steps for i in range(n_steps + 1)]
    grid_v = [net_gex_at(s) for s in grid_s]

    crossings: list[float] = []
    for i in range(len(grid_s) - 1):
        v0, v1 = grid_v[i], grid_v[i + 1]
        if v0 == 0.0:
            crossings.append(grid_s[i])
        elif (v0 < 0.0 < v1) or (v0 > 0.0 > v1):
            frac = abs(v0) / (abs(v0) + abs(v1))
            crossings.append(grid_s[i] + frac * (grid_s[i + 1] - grid_s[i]))

    if not crossings:
        return None
    return min(crossings, key=lambda x: abs(x - spot))


def _compute_profile_flip_fallback(strikes: list[StrikeGex], spot: float) -> float | None:
    """Fallback zero-crossing from adjacent strike Net GEX sign changes nearest to spot."""
    if len(strikes) < 2:
        return None
    crossings: list[float] = []
    for i in range(len(strikes) - 1):
        s0, s1 = strikes[i], strikes[i + 1]
        v0, v1 = s0.net_gex_cr, s1.net_gex_cr
        if (v0 < 0.0 < v1) or (v0 > 0.0 > v1):
            frac = abs(v0) / (abs(v0) + abs(v1))
            crossings.append(s0.strike + frac * (s1.strike - s0.strike))
    if not crossings:
        return None
    return min(crossings, key=lambda x: abs(x - spot))


def compute_gex_profile(
    legs: Sequence[Any],
    *,
    spot: float,
    expiry: date,
    underlying: str = "NIFTY",
    as_of: datetime | None = None,
    max_pain_strike: float | None = None,
) -> GexProfile:
    """Compute live Dealer GEX profile, Gamma/OI Walls, and BS Zero-Gamma Flip.

    Accepts either LegRow objects or dicts with keys:
      strike, option_type, oi, gamma (optional), iv (optional).
    """
    ts = as_ist(as_of or now_ist())
    t_years = time_to_expiry_years(expiry, ts)
    factor = (spot * spot) * 0.01 / 1e7

    # Collect per-strike aggregates and BS inputs
    by_strike: dict[float, dict[str, float]] = {}
    bs_inputs: list[tuple[float, str, float, float]] = []

    for leg in legs:
        strike = _pos_float(_get(leg, "strike"))
        side = str(_get(leg, "option_type", "") or "").strip().upper()
        if strike is None or side not in {"CE", "PE"}:
            continue
        oi_val = _pos_float(_get(leg, "oi"))
        oi_shares = oi_val or 0.0

        sigma = _normalize_iv(_pos_float(_get(leg, "iv")))
        gamma_val = _pos_float(_get(leg, "gamma"))
        if gamma_val is None and sigma is not None and spot > 0:
            gamma_val = bs_gamma(spot, strike, t_years, sigma)

        if oi_shares > 0 and sigma is not None:
            bs_inputs.append((strike, side, oi_shares, sigma))

        gex_cr = (gamma_val or 0.0) * oi_shares * factor
        bucket = by_strike.setdefault(
            strike,
            {"call_gex": 0.0, "put_gex": 0.0, "call_oi": 0.0, "put_oi": 0.0},
        )
        if side == "CE":
            bucket["call_gex"] += gex_cr
            bucket["call_oi"] += oi_shares
        else:
            bucket["put_gex"] -= gex_cr
            bucket["put_oi"] += oi_shares

    strike_rows: list[StrikeGex] = []
    for k in sorted(by_strike.keys()):
        b = by_strike[k]
        cg = b["call_gex"]
        pg = b["put_gex"]
        strike_rows.append(
            StrikeGex(
                strike=k,
                call_gex_cr=cg,
                put_gex_cr=pg,
                net_gex_cr=cg + pg,
                abs_gex_cr=abs(cg) + abs(pg),
                call_oi=int(round(b["call_oi"])),
                put_oi=int(round(b["put_oi"])),
            )
        )

    total_call_gex = sum(s.call_gex_cr for s in strike_rows)
    total_put_gex = sum(s.put_gex_cr for s in strike_rows)
    net_gex = total_call_gex + total_put_gex

    call_gamma_wall = (
        max(strike_rows, key=lambda s: s.call_gex_cr).strike
        if any(s.call_gex_cr > 0 for s in strike_rows)
        else None
    )
    put_gamma_wall = (
        min(strike_rows, key=lambda s: s.put_gex_cr).strike
        if any(s.put_gex_cr < 0 for s in strike_rows)
        else None
    )
    call_oi_wall = (
        max(strike_rows, key=lambda s: s.call_oi).strike
        if any(s.call_oi > 0 for s in strike_rows)
        else None
    )
    put_oi_wall = (
        max(strike_rows, key=lambda s: s.put_oi).strike
        if any(s.put_oi > 0 for s in strike_rows)
        else None
    )

    if max_pain_strike is None and strike_rows:
        mp_rows = [OptionOiRow(s.strike, float(s.call_oi) if s.call_oi > 0 else None, float(s.put_oi) if s.put_oi > 0 else None) for s in strike_rows]
        mp_res = compute_max_pain(mp_rows)
        max_pain_strike = mp_res.max_pain_strike

    flip = _compute_bs_zero_gamma_flip(spot, t_years, bs_inputs)
    flip_method = "black_scholes"
    if flip is None:
        flip = _compute_profile_flip_fallback(strike_rows, spot)
        flip_method = "profile_fallback" if flip is not None else "none"

    if flip is not None:
        gex_regime = "ABOVE_FLIP" if spot >= flip else "BELOW_FLIP"
    else:
        gex_regime = "ABOVE_FLIP" if net_gex >= 0 else "BELOW_FLIP"

    def _dist(level: float | None) -> float | None:
        return None if level is None else spot - level

    return GexProfile(
        underlying=underlying.strip().upper(),
        expiry=expiry,
        as_of=ts,
        spot=spot,
        total_call_gex_cr=total_call_gex,
        total_put_gex_cr=total_put_gex,
        net_gex_cr=net_gex,
        zero_gamma_flip=flip,
        flip_method=flip_method,
        gex_regime=gex_regime,
        call_gamma_wall=call_gamma_wall,
        put_gamma_wall=put_gamma_wall,
        call_oi_wall=call_oi_wall,
        put_oi_wall=put_oi_wall,
        max_pain_strike=max_pain_strike,
        distance_to_flip_pts=_dist(flip),
        distance_to_put_gamma_wall_pts=_dist(put_gamma_wall),
        distance_to_call_gamma_wall_pts=_dist(call_gamma_wall),
        distance_to_put_oi_wall_pts=_dist(put_oi_wall),
        distance_to_call_oi_wall_pts=_dist(call_oi_wall),
        strikes=tuple(strike_rows),
    )
