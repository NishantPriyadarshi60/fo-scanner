"""Probe 1-min index futures history (Dhan POST /charts/intraday via dhanhq.intraday_minute_data).

Reports bar count, OI presence / non-zero / stickiness, missing & duplicate minutes, and an
optional timestamp-alignment check against recorded chain_snapshots.

Usage:
  python scripts/probe_futures_1m.py --demo
  python scripts/probe_futures_1m.py --from-json raw_intraday.json [--snapshots-json snaps.json]
  python scripts/probe_futures_1m.py --security-id 52175 --from 2026-12-07 --to 2026-12-11 \\
      [--snapshots-db] [--save-raw raw.json] [--save-out futures.json]
  python scripts/probe_futures_1m.py --scrip-master api-scrip-master.csv --from ... --to ...

Live mode uses the existing Settings (.env) and the read-only adapter. Nothing is written
to Postgres; --snapshots-db reads chain_snapshots in a READ ONLY transaction.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.market_calendar import IST  # noqa: E402
from fo_scanner.probes.futures_1m import (  # noqa: E402
    alignment_check,
    analyze_futures_bars,
    demo_futures_bars,
    demo_snapshots,
    resolve_futures_security_id,
    to_payload,
)
from fo_scanner.providers.dhan_history import parse_intraday_bars, save_futures_bars  # noqa: E402


def _print(report: dict) -> None:
    print(f"bars={report['bars']} unique={report['unique_timestamps']} duplicates={report['duplicates']} "
          f"out_of_order={report['out_of_order']} first={report['first']} last={report['last']}")
    oi = report["oi"]
    print(f"OI: {report['oi_verdict']} · non-null {oi['non_null_pct']}% · non-zero {oi['non_zero_pct']}% · "
          f"zero-ΔOI consecutive {report['oi_stickiness_all']['zero_change_pct']}% · "
          f"median bars between OI changes {report['oi_stickiness_all']['median_bars_between_changes']}")
    for d in report["days"]:
        print(f"  {d['date']}: {d['bars']}/{d['expected_bars']} bars · missing {d['missing_minutes']} "
              f"{d['first_missing']} · outside session {d['outside_session']}")
    if "alignment" in report:
        a = report["alignment"]
        print(f"Alignment: {a['matched_to_bar']}/{a['snapshots']} snapshots matched ({a['coverage_pct']}%) · "
              f"median sec into minute {a['seconds_into_minute_median']} · |fut−F| same-minute "
              f"{a['abs_diff_same_minute_median']} vs previous-minute {a['abs_diff_previous_minute_median']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Probe Dhan 1-min futures history (read-only)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--demo", action="store_true", help="synthetic bars, no network")
    src.add_argument("--from-json", help="saved raw intraday response (SDK envelope or body)")
    ap.add_argument("--security-id", help="NSE_FNO FUTIDX security id (current contract)")
    ap.add_argument("--scrip-master", help="local Dhan scrip-master CSV to resolve --security-id")
    ap.add_argument("--underlying", default="NIFTY")
    ap.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    ap.add_argument("--to", dest="to_date", help="YYYY-MM-DD")
    ap.add_argument("--interval", type=int, default=1)
    ap.add_argument("--snapshots-json", help="JSON list of {received_at, synthetic_f} for alignment")
    ap.add_argument("--snapshots-db", action="store_true", help="read chain_snapshots (read-only) for alignment")
    ap.add_argument("--save-raw", help="write the raw API response here")
    ap.add_argument("--save-out", help="write normalized bars (fo_scanner.futures_1m.v1)")
    ap.add_argument("--json-out", help="write the probe report as JSON")
    a = ap.parse_args(argv)

    snapshots = None
    meta: dict = {"underlying": a.underlying, "interval": a.interval}
    if a.demo:
        days = [date(2026, 12, 7) + timedelta(days=i) for i in range(5)]
        bars = demo_futures_bars(days)
        parsed = parse_intraday_bars({"status": "success", "remarks": "", "data": to_payload(bars)})
        snapshots = demo_snapshots(parsed.bars)
        meta["source"] = "demo"
    elif a.from_json:
        parsed = parse_intraday_bars(json.loads(Path(a.from_json).read_text(encoding="utf-8")))
        meta["source"] = f"file:{Path(a.from_json).name}"
    else:
        if not (a.from_date and a.to_date):
            ap.error("live mode needs --from and --to (or use --demo / --from-json)")
        sid = a.security_id
        if not sid and a.scrip_master:
            info = resolve_futures_security_id(a.scrip_master, a.underlying, date.fromisoformat(a.from_date))
            sid = info["security_id"]
            meta["contract"] = {k: str(v) for k, v in info.items()}
            print(f"Resolved {a.underlying} futures: {info}")
        if not sid:
            ap.error("live mode needs --security-id or --scrip-master")
        from fo_scanner.providers.dhan_adapter import DhanAdapter

        parsed, raw = DhanAdapter().futures_intraday_minutes(
            sid, date.fromisoformat(a.from_date), date.fromisoformat(a.to_date), interval=a.interval)
        meta.update(source="dhan_intraday", security_id=str(sid))
        if a.save_raw:
            Path(a.save_raw).write_text(json.dumps(raw), encoding="utf-8")

    report = analyze_futures_bars(parsed.bars, a.interval)
    report["parse_warnings"] = parsed.warnings
    report["fields_present"] = list(parsed.fields_present)
    report["meta"] = meta
    if a.snapshots_json:
        snapshots = json.loads(Path(a.snapshots_json).read_text(encoding="utf-8"))
    elif a.snapshots_db and parsed.bars:
        from fo_scanner.insights.postgres_source import PostgresChainSource

        first, last = parsed.bars[0].ts, parsed.bars[-1].ts + timedelta(minutes=1)
        snapshots = PostgresChainSource().snapshot_points(a.underlying, first, last)
    if snapshots is not None:
        report["alignment"] = alignment_check(parsed.bars, snapshots)
    _print(report)
    if a.save_out:
        save_futures_bars(a.save_out, parsed.bars, meta)
        print(f"saved normalized bars → {a.save_out}")
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
