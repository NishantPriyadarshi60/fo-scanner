"""rollingoption (expired options) probe: span behaviour, fields, OI stickiness, missingness."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Sequence

from fo_scanner.market_calendar import as_ist
from fo_scanner.probes.common import field_stats, minute_floor, session_minutes, stickiness
from fo_scanner.providers.dhan_history import ROLLING_FIELDS, RollingOptionBar


def analyze_rolling(bars: Sequence[RollingOptionBar], calls: Sequence[dict] = ()) -> dict:
    fields = {f: field_stats(getattr(b, f) for b in bars) for f in ROLLING_FIELDS}
    by_label: dict[tuple, list[RollingOptionBar]] = defaultdict(list)
    by_contract: dict[tuple, list[RollingOptionBar]] = defaultdict(list)
    for b in sorted(bars, key=lambda x: x.ts):
        d = as_ist(b.ts).date()
        by_label[(b.label, b.option_type, d)].append(b)
        if b.strike is not None:
            by_contract[(b.strike, b.option_type, d)].append(b)
    # Stickiness on real contracts (same strike), consecutive minutes only.
    zero = pairs = 0
    for series in by_contract.values():
        for a, c in zip(series, series[1:]):
            if (c.ts - a.ts).total_seconds() == 60 and a.oi is not None and c.oi is not None:
                pairs += 1
                zero += a.oi == c.oi
    label_rows = []
    for (label, typ, d), series in sorted(by_label.items(), key=lambda kv: (kv[0][2], kv[0][0], kv[0][1])):
        have = {minute_floor(b.ts) for b in series}
        strikes = [b.strike for b in series if b.strike is not None]
        rolls = sum(1 for a, c in zip(strikes, strikes[1:]) if a != c)
        label_rows.append({
            "date": d.isoformat(), "label": label, "type": typ, "bars": len(series),
            "missing_minutes": sum(1 for m in session_minutes(d) if m not in have),
            "strike_rolls": rolls, "distinct_strikes": len(set(strikes)),
            "oi_stickiness_label_series": stickiness([b.oi for b in series])["zero_change_pct"],
        })
    days = sorted({as_ist(b.ts).date() for b in bars})
    return {
        "bars": len(bars),
        "days": [d.isoformat() for d in days],
        "labels": sorted({b.label for b in bars}),
        "fields": fields,
        "fields_missing_entirely": [f for f, s in fields.items() if not s["non_null_pct"]],
        "oi_stickiness_contract_pct": round(100.0 * zero / pairs, 2) if pairs else None,
        "oi_consecutive_pairs": pairs,
        "per_label_day": label_rows,
        "calls": list(calls),
        "span_behaviour": span_summary(calls),
    }


def span_summary(calls: Sequence[dict]) -> dict:
    """From span-test calls ({requested_days, trading_days_returned, error})."""
    if not calls:
        return {"tested": False}
    ok = [c for c in calls if not c.get("error")]
    full = [c for c in ok if c.get("trading_days_returned", 0) >= c.get("requested_trading_days", 1)]
    return {
        "tested": True,
        "max_requested_calendar_days_ok": max((c["requested_days"] for c in ok), default=None),
        "max_trading_days_returned": max((c.get("trading_days_returned", 0) for c in ok), default=0),
        "largest_span_fully_returned": max((c["requested_days"] for c in full), default=None),
        "errors": [{"requested_days": c["requested_days"], "error": c["error"]} for c in calls if c.get("error")],
    }


def to_rolling_payload(bars: Sequence[RollingOptionBar]) -> dict:
    """Inverse of parse_rolling_option for one label (Dhan body shape incl. outer `data`)."""
    out = {"ce": None, "pe": None}
    for side, typ in (("ce", "CE"), ("pe", "PE")):
        sel = [b for b in bars if b.option_type == typ]
        if not sel:
            continue
        out[side] = {f: [getattr(b, f) for b in sel] for f in ROLLING_FIELDS}
        out[side]["timestamp"] = [int(b.ts.timestamp()) for b in sel]
    return {"data": out}


def trading_days_between(a: date, b: date) -> int:
    from datetime import timedelta
    n, d = 0, a
    while d <= b:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n
