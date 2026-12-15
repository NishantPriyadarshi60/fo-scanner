"""Probe Dhan expired-options history (POST /charts/rollingoption via dhanhq.expired_options_data).

Reports days-per-call behaviour (span test), available fields (OI, IV, volume, OHLC, strike,
spot), OI stickiness, missingness and strike rolls. --save-out writes the normalized Stage A
input (close prices, no bid/ask) for scripts/run_stage_a_ablation.py.

Usage:
  python scripts/probe_rolling_option.py --demo [--save-out data/stage_a_demo.json.gz]
  python scripts/probe_rolling_option.py --from-json saved.json     # raw response(s) or normalized file
  python scripts/probe_rolling_option.py --from 2026-11-03 --to 2026-11-03 --band 5 \\
      [--expiry-flag WEEK --expiry-code 1] [--span-test] [--save-raw raw.json] [--save-out out.json.gz]
  # add futures for the label/M1: --futures futures.json (from probe_futures_1m.py --save-out)

Live mode uses Settings + the read-only adapter (no orders, no DB writes). Calls are spaced ≥1 s.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.probes.rolling_option import analyze_rolling, to_rolling_payload, trading_days_between  # noqa: E402
from fo_scanner.providers.dhan_history import (  # noqa: E402
    ROLLING_FORMAT,
    load_futures_bars,
    load_rolling_dataset,
    parse_rolling_option,
    save_rolling_dataset,
    strike_label,
)


def _labels(band: int) -> list[str]:
    return [strike_label(o) for o in range(-band, band + 1)]


def _from_json(path: str):
    if path.endswith(".gz"):
        ob, fb, meta = load_rolling_dataset(path)
        return ob, fb, meta, []
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(doc, dict) and doc.get("format") == ROLLING_FORMAT:
        ob, fb, meta = load_rolling_dataset(path)
        return ob, fb, meta, []
    items = doc if isinstance(doc, list) else [{"label": "ATM", "response": doc}]
    bars, warnings = [], []
    for it in items:
        pr = parse_rolling_option(it.get("response", it), label=it.get("label", "ATM"))
        bars += pr.bars
        warnings += pr.warnings
    return bars, [], {"source": f"file:{Path(path).name}", "parse_warnings": warnings}, []


def _span_test(adapter, underlying, end: date, flag: str, code: int, spans=(1, 2, 5, 10, 30)) -> list[dict]:
    out = []
    for n in spans:
        start = end - timedelta(days=n - 1)
        row = {"requested_days": n, "from": start.isoformat(), "to": end.isoformat(),
               "requested_trading_days": trading_days_between(start, end)}
        try:
            pr, _ = adapter.expired_options(underlying, start, end, strike="ATM", option_type="CALL",
                                            expiry_flag=flag, expiry_code=code)
            row["bars"] = len(pr.bars)
            row["trading_days_returned"] = len({b.ts.date() for b in pr.bars})
        except Exception as exc:  # noqa: BLE001 - report, keep probing
            row["error"] = f"{type(exc).__name__}: {exc}"[:200]
        out.append(row)
        print(f"  span {n:>2}d → {row.get('bars', '—')} bars, {row.get('trading_days_returned', '—')} days "
              f"{row.get('error', '')}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Probe Dhan rollingoption (expired options) history (read-only)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--demo", action="store_true")
    src.add_argument("--from-json")
    ap.add_argument("--from", dest="from_date")
    ap.add_argument("--to", dest="to_date")
    ap.add_argument("--underlying", default="NIFTY", choices=["NIFTY", "BANKNIFTY"])
    ap.add_argument("--band", type=int, default=5, help="labels ATM-N..ATM+N (max 10)")
    ap.add_argument("--expiry-flag", default="WEEK", choices=["WEEK", "MONTH"])
    ap.add_argument("--expiry-code", type=int, default=1, choices=[1, 2, 3])
    ap.add_argument("--interval", type=int, default=1)
    ap.add_argument("--span-test", action="store_true", help="probe days-per-call with 1/2/5/10/30-day requests")
    ap.add_argument("--demo-days", type=int, default=3)
    ap.add_argument("--futures", help="normalized futures file to bundle into --save-out")
    ap.add_argument("--save-raw")
    ap.add_argument("--save-out")
    ap.add_argument("--json-out")
    a = ap.parse_args(argv)
    if not 0 <= a.band <= 10:
        ap.error("--band must be 0..10")

    calls: list[dict] = []
    futures = []
    if a.demo:
        from fo_scanner.ablation.demo import demo_history

        ob, futures, meta = demo_history(a.demo_days, band=a.band)
        # round-trip through the documented response shape to exercise the parser
        bars = []
        for lab in _labels(a.band):
            sel = [b for b in ob if b.label == lab]
            bars += parse_rolling_option({"status": "success", "remarks": "", "data": to_rolling_payload(sel)},
                                         label=lab).bars
        calls = [{"requested_days": n, "requested_trading_days": n, "trading_days_returned": min(n, 1),
                  "note": "demo emulates the documented 1-day-per-call limit"} for n in (1, 2, 5)]
    elif a.from_json:
        bars, futures, meta, calls = _from_json(a.from_json)
    else:
        if not (a.from_date and a.to_date):
            ap.error("live mode needs --from and --to (or --demo / --from-json)")
        from fo_scanner.providers.dhan_adapter import BANKNIFTY, NIFTY, DhanAdapter

        und = NIFTY if a.underlying == "NIFTY" else BANKNIFTY
        adapter = DhanAdapter()
        start, end = date.fromisoformat(a.from_date), date.fromisoformat(a.to_date)
        if a.span_test:
            print("Span test (ATM CALL):")
            calls = _span_test(adapter, und, end, a.expiry_flag, a.expiry_code)
        bars, raws = [], []
        d = start
        while d <= end:  # docs: up to one day per call → request day by day
            if d.weekday() < 5:
                for lab in _labels(a.band):
                    for opt in ("CALL", "PUT"):
                        try:
                            pr, raw = adapter.expired_options(und, d, d, strike=lab, option_type=opt,
                                                              expiry_flag=a.expiry_flag, expiry_code=a.expiry_code,
                                                              interval=a.interval)
                            bars += pr.bars
                            if a.save_raw:
                                raws.append({"label": lab, "option": opt, "date": d.isoformat(), "response": raw})
                        except Exception as exc:  # noqa: BLE001
                            print(f"  {d} {lab} {opt}: {type(exc).__name__}: {exc}"[:200])
            d += timedelta(days=1)
        if a.save_raw:
            Path(a.save_raw).write_text(json.dumps(raws), encoding="utf-8")
        meta = {"source": "dhan_rollingoption", "underlying": a.underlying, "expiry_flag": a.expiry_flag,
                "expiry_code": a.expiry_code, "interval": a.interval, "from_date": a.from_date,
                "to_date": a.to_date, "band": a.band}
    if a.futures:
        futures, _ = load_futures_bars(a.futures)

    report = analyze_rolling(bars, calls)
    report["meta"] = meta
    f = report["fields"]
    print(f"bars={report['bars']} days={report['days']} labels={len(report['labels'])}")
    print("fields: " + ", ".join(f"{k} {v['non_null_pct']}%/{v['non_zero_pct']}%nz" for k, v in f.items()))
    print(f"missing entirely: {report['fields_missing_entirely'] or 'none'} · OI zero-Δ on consecutive minutes "
          f"(same strike): {report['oi_stickiness_contract_pct']}% of {report['oi_consecutive_pairs']} pairs")
    rolls = sum(r["strike_rolls"] for r in report["per_label_day"])
    miss = sum(r["missing_minutes"] for r in report["per_label_day"])
    print(f"strike rolls within label series: {rolls} · missing label-minutes: {miss}")
    print(f"span behaviour: {report['span_behaviour']}")
    if a.save_out:
        save_rolling_dataset(a.save_out, bars, meta, futures)
        print(f"saved Stage A input (close prices, no bid/ask) → {a.save_out}")
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
