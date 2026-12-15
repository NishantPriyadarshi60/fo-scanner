"""1-min futures history probe: bar coverage, OI presence/stickiness, snapshot alignment."""

from __future__ import annotations

import csv
import math
import random
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Sequence

from fo_scanner.market_calendar import as_ist
from fo_scanner.probes.common import field_stats, in_session, minute_floor, session_minutes, stickiness
from fo_scanner.providers.dhan_history import MinuteBar


def analyze_futures_bars(bars: Sequence[MinuteBar], interval: int = 1) -> dict:
    ts = [as_ist(b.ts) for b in bars]
    counts = Counter(ts)
    duplicates = sum(c - 1 for c in counts.values() if c > 1)
    out_of_order = sum(1 for a, b in zip(ts, ts[1:]) if b < a)
    uniq = sorted(counts)
    by_day: dict[date, list[MinuteBar]] = defaultdict(list)
    for b in sorted(bars, key=lambda x: x.ts):
        by_day[as_ist(b.ts).date()].append(b)
    days = []
    for d, day_bars in sorted(by_day.items()):
        have = {minute_floor(b.ts) for b in day_bars}
        expected = session_minutes(d, interval)
        missing = [m for m in expected if m not in have]
        oi = [b.oi for b in day_bars]
        days.append(
            {
                "date": d.isoformat(),
                "bars": len(day_bars),
                "expected_bars": len(expected),
                "missing_minutes": len(missing),
                "first_missing": [m.strftime("%H:%M") for m in missing[:5]],
                "outside_session": sum(1 for b in day_bars if not in_session(b.ts)),
                "oi_stickiness": stickiness(oi),
            }
        )
    oi_all = [b.oi for b in bars]
    oi_s = field_stats(oi_all)
    if not bars:
        verdict = "no bars returned"
    elif not oi_s["non_null_pct"]:
        verdict = "OI missing (request with oi=true? instrument may not carry OI)"
    elif not oi_s["non_zero_pct"]:
        verdict = "OI field present but all zero"
    else:
        verdict = "OI populated"
    return {
        "bars": len(bars),
        "unique_timestamps": len(uniq),
        "duplicates": duplicates,
        "out_of_order": out_of_order,
        "first": uniq[0].isoformat() if uniq else None,
        "last": uniq[-1].isoformat() if uniq else None,
        "seconds_not_zero": sum(1 for t in uniq if t.second or t.microsecond),
        "days": days,
        "close": field_stats(b.close for b in bars),
        "volume": field_stats(b.volume for b in bars),
        "oi": oi_s,
        "oi_stickiness_all": stickiness(oi_all),
        "oi_verdict": verdict,
    }


def alignment_check(bars: Sequence[MinuteBar], snapshots: Sequence[dict]) -> dict:
    """Map each recorded snapshot to the 1-min bar whose minute contains received_at.

    `snapshots`: dicts with `received_at` (datetime/ISO) and optional `synthetic_f`.
    Bar timestamps are treated as candle *start* (Dhan epoch) — verify live.
    """
    by_min = {minute_floor(b.ts): b for b in bars}
    matched, lags, diffs, prev_diffs = 0, [], [], []
    rows = 0
    for s in snapshots:
        ra = s["received_at"]
        ra = as_ist(datetime.fromisoformat(ra) if isinstance(ra, str) else ra)
        rows += 1
        m = minute_floor(ra)
        bar = by_min.get(m)
        if bar is None:
            continue
        matched += 1
        lags.append((ra - m).total_seconds())
        f = s.get("synthetic_f")
        if f is not None and bar.close is not None:
            diffs.append(bar.close - float(f))
            prev = by_min.get(m - timedelta(minutes=1))
            if prev is not None and prev.close is not None:
                prev_diffs.append(prev.close - float(f))
    def med_abs(x):
        return round(median(abs(v) for v in x), 3) if x else None
    return {
        "snapshots": rows,
        "matched_to_bar": matched,
        "coverage_pct": round(100.0 * matched / rows, 2) if rows else None,
        "seconds_into_minute_median": median(lags) if lags else None,
        "futures_minus_synth_f_median": round(median(diffs), 3) if diffs else None,
        "abs_diff_same_minute_median": med_abs(diffs),
        "abs_diff_previous_minute_median": med_abs(prev_diffs),
        "note": "Futures vs synthetic F differ by expiry carry when expiries differ; compare same-minute vs previous-minute |diff| to judge timestamp convention.",
    }


def resolve_futures_security_id(scrip_master_csv: str | Path, underlying: str = "NIFTY", on: date | None = None) -> dict:
    """Nearest non-expired FUTIDX contract for `underlying` from a local Dhan scrip-master CSV
    (compact `api-scrip-master.csv` or detailed file)."""
    on = on or date.today()
    best = None
    with open(scrip_master_csv, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            inst = row.get("SEM_INSTRUMENT_NAME") or row.get("INSTRUMENT")
            exch = row.get("SEM_EXM_EXCH_ID") or row.get("EXCH_ID")
            if inst != "FUTIDX" or exch != "NSE":
                continue
            sym = (row.get("UNDERLYING_SYMBOL") or row.get("SM_SYMBOL_NAME") or row.get("SEM_TRADING_SYMBOL") or "").upper()
            if not (sym == underlying or sym.startswith(underlying + "-")):
                continue
            raw_exp = (row.get("SEM_EXPIRY_DATE") or row.get("SM_EXPIRY_DATE") or "")[:10]
            try:
                exp = date.fromisoformat(raw_exp)
            except ValueError:
                continue
            if exp < on:
                continue
            sid = row.get("SEM_SMST_SECURITY_ID") or row.get("SECURITY_ID")
            if best is None or exp < best["expiry"]:
                best = {"security_id": sid, "expiry": exp, "symbol": row.get("SEM_TRADING_SYMBOL") or row.get("DISPLAY_NAME")}
    if best is None:
        raise LookupError(f"no active NSE FUTIDX contract for {underlying} in {scrip_master_csv}")
    return best


def demo_futures_bars(days: Sequence[date], *, seed: int = 3, start_price: float = 26000.0,
                      oi_update_every: int = 3, gap_minutes: int = 2) -> list[MinuteBar]:
    """Synthetic 1-min futures with sticky OI (changes every N minutes) and a few gaps."""
    rng = random.Random(seed)
    price, oi = start_price, 12_500_000.0
    out: list[MinuteBar] = []
    for d in days:
        mins = session_minutes(d)
        drop = set(rng.sample(range(1, len(mins)), gap_minutes)) if gap_minutes else set()
        for i, m in enumerate(mins):
            o = price
            price *= math.exp(rng.gauss(0, 0.0004))
            hi, lo = max(o, price) * (1 + abs(rng.gauss(0, 0.0001))), min(o, price) * (1 - abs(rng.gauss(0, 0.0001)))
            if i % oi_update_every == 0:
                oi = max(1e6, oi + rng.gauss(0, 20_000))
            if i in drop:
                continue
            out.append(MinuteBar(m, round(o, 2), round(hi, 2), round(lo, 2), round(price, 2), float(rng.randint(5_000, 80_000)), float(int(oi / 75) * 75)))
    return out


def demo_snapshots(bars: Sequence[MinuteBar], every: int = 15, carry: float = 18.0) -> list[dict]:
    out = []
    for b in bars[::every]:
        out.append({"received_at": (b.ts + timedelta(seconds=7)).isoformat(),
                    "synthetic_f": None if b.close is None else b.close - carry})
    return out


def to_payload(bars: Sequence[MinuteBar]) -> dict:
    """Inverse of parse_intraday_bars (Dhan body shape) — for --demo/--from-json tests."""
    return {
        "open": [b.open for b in bars], "high": [b.high for b in bars], "low": [b.low for b in bars],
        "close": [b.close for b in bars], "volume": [b.volume for b in bars],
        "timestamp": [int(b.ts.timestamp()) for b in bars], "open_interest": [b.oi for b in bars],
    }
