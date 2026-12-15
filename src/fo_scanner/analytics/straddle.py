"""ATM straddle, straddle IV and market-implied expected-move band.

Per snapshot: ATM strike = recorded `atm_strike` (strike nearest synthetic F),
falling back to the strike nearest synthetic F, then nearest spot. Prices
prefer a valid bid/ask mid, falling back to last traded price. The band is
[anchor − straddle, anchor + straddle] with anchor = synthetic F (fallback spot).
The band is the options market's own implied range — not a forecast or signal.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence

from fo_scanner.market_calendar import as_ist


@dataclass(frozen=True)
class QuoteLeg:
    strike: float
    option_type: str  # CE | PE
    bid: float | None
    ask: float | None
    last_price: float | None
    iv: float | None


@dataclass(frozen=True)
class StraddleInput:
    received_at: datetime
    atm_strike: float | None
    synthetic_f: float | None
    underlying_ltp: float | None
    legs: tuple[QuoteLeg, ...]


@dataclass(frozen=True)
class StraddlePoint:
    received_at: datetime
    atm_strike: float | None
    atm_source: str
    ce_price: float | None
    pe_price: float | None
    ce_source: str
    pe_source: str
    straddle: float | None
    ce_iv: float | None
    pe_iv: float | None
    straddle_iv: float | None
    iv_legs: int
    anchor: float | None
    anchor_source: str
    band_lower: float | None
    band_upper: float | None
    band_pct: float | None

    def as_dict(self) -> dict:
        def r(x):
            return None if x is None else round(x, 4)

        return {
            "received_at": as_ist(self.received_at).isoformat(),
            "atm_strike": self.atm_strike,
            "atm_source": self.atm_source,
            "ce_price": r(self.ce_price),
            "pe_price": r(self.pe_price),
            "ce_source": self.ce_source,
            "pe_source": self.pe_source,
            "straddle": r(self.straddle),
            "ce_iv": r(self.ce_iv),
            "pe_iv": r(self.pe_iv),
            "straddle_iv": r(self.straddle_iv),
            "iv_legs": self.iv_legs,
            "anchor": r(self.anchor),
            "anchor_source": self.anchor_source,
            "band_lower": r(self.band_lower),
            "band_upper": r(self.band_upper),
            "band_pct": r(self.band_pct),
        }


def quote_price(bid: float | None, ask: float | None, last: float | None) -> tuple[float | None, str]:
    """Valid mid if bid/ask positive and not crossed, else positive LTP, else none."""
    if bid is not None and ask is not None and bid > 0 and ask > 0 and ask >= bid:
        return 0.5 * (bid + ask), "mid"
    if last is not None and last > 0:
        return float(last), "ltp"
    return None, "none"


def _positive(x: float | None) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 and v == v else None


def _pick_atm(
    inp: StraddleInput, by_strike: dict[float, dict[str, QuoteLeg]]
) -> tuple[float | None, str]:
    paired = sorted(k for k, v in by_strike.items() if "CE" in v and "PE" in v)
    if not paired:
        return None, "none"
    if inp.atm_strike is not None and float(inp.atm_strike) in by_strike and float(inp.atm_strike) in paired:
        return float(inp.atm_strike), "recorded_atm"
    if inp.synthetic_f is not None:
        return min(paired, key=lambda k: abs(k - inp.synthetic_f)), "nearest_synthetic_f"
    if inp.underlying_ltp is not None:
        return min(paired, key=lambda k: abs(k - inp.underlying_ltp)), "nearest_spot"
    return None, "none"


def compute_straddle_point(inp: StraddleInput) -> StraddlePoint:
    by_strike: dict[float, dict[str, QuoteLeg]] = {}
    for leg in inp.legs:
        by_strike.setdefault(float(leg.strike), {})[leg.option_type] = leg
    atm, atm_source = _pick_atm(inp, by_strike)
    ce = by_strike.get(atm, {}).get("CE") if atm is not None else None
    pe = by_strike.get(atm, {}).get("PE") if atm is not None else None
    ce_price, ce_src = quote_price(ce.bid, ce.ask, ce.last_price) if ce else (None, "none")
    pe_price, pe_src = quote_price(pe.bid, pe.ask, pe.last_price) if pe else (None, "none")
    straddle = ce_price + pe_price if (ce_price is not None and pe_price is not None) else None

    ce_iv = _positive(ce.iv) if ce else None
    pe_iv = _positive(pe.iv) if pe else None
    ivs = [v for v in (ce_iv, pe_iv) if v is not None]
    straddle_iv = sum(ivs) / len(ivs) if ivs else None

    anchor, anchor_src = None, "none"
    if _positive(inp.synthetic_f) is not None:
        anchor, anchor_src = float(inp.synthetic_f), "synthetic_f"
    elif _positive(inp.underlying_ltp) is not None:
        anchor, anchor_src = float(inp.underlying_ltp), "underlying_ltp"

    lower = upper = pct = None
    if anchor is not None and straddle is not None:
        lower, upper = anchor - straddle, anchor + straddle
        pct = straddle / anchor * 100.0
    return StraddlePoint(
        received_at=inp.received_at,
        atm_strike=atm,
        atm_source=atm_source,
        ce_price=ce_price,
        pe_price=pe_price,
        ce_source=ce_src,
        pe_source=pe_src,
        straddle=straddle,
        ce_iv=ce_iv,
        pe_iv=pe_iv,
        straddle_iv=straddle_iv,
        iv_legs=len(ivs),
        anchor=anchor,
        anchor_source=anchor_src,
        band_lower=lower,
        band_upper=upper,
        band_pct=pct,
    )


def summarize_straddle_series(points: Sequence[StraddlePoint]) -> dict:
    valid = [p for p in points if p.straddle is not None]
    iv_valid = [p for p in points if p.straddle_iv is not None]
    summary: dict = {
        "points": len(points),
        "valid_points": len(valid),
        "latest": valid[-1].as_dict() if valid else None,
        "straddle_change": None,
        "straddle_change_pct": None,
        "straddle_iv_change": None,
    }
    if len(valid) >= 2:
        a, b = valid[0].straddle, valid[-1].straddle
        summary["straddle_change"] = round(b - a, 4)
        summary["straddle_change_pct"] = round((b - a) / a * 100.0, 4) if a else None
    if len(iv_valid) >= 2:
        summary["straddle_iv_change"] = round(
            iv_valid[-1].straddle_iv - iv_valid[0].straddle_iv, 4
        )
    return {"series": [p.as_dict() for p in points], "summary": summary}


def straddle_series(inputs: Iterable[StraddleInput]) -> dict:
    return summarize_straddle_series([compute_straddle_point(i) for i in inputs])
