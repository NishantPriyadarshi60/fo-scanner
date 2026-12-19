"""Export our 1-minute orderflow bars and compare them with a GoCharting export.

Usage:
  python scripts/calibrate_gocharting.py --export --date 2026-12-21 --out data/our_bars_2026-12-21.csv
  python scripts/calibrate_gocharting.py --compare gocharting.csv --ours data/our_bars_2026-12-21.csv
  python scripts/calibrate_gocharting.py --compare gocharting.csv --date 2026-12-21
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.orderflow.calibration import (  # noqa: E402
    compare_with_gocharting_csv,
    export_orderflow_bars_csv,
    format_calibration_report,
    load_orderflow_bars_from_db,
    read_bars_csv,
)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="GoCharting calibration helper")
    p.add_argument("--export", action="store_true", help="Export our 1m bars for --date to --out")
    p.add_argument("--compare", metavar="GOCHARTING_CSV", default=None, help="GoCharting export to compare")
    p.add_argument("--ours", default=None, help="Our exported CSV (otherwise --date is read from Postgres)")
    p.add_argument("--date", default=None, help="IST trading day YYYY-MM-DD")
    p.add_argument("--out", default=None, help="Output CSV path for --export")
    p.add_argument("--symbol-prefix", default="NIFTY")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    if not a.export and not a.compare:
        p.error("choose --export and/or --compare")
    day = date.fromisoformat(a.date) if a.date else None

    if a.export:
        if day is None:
            p.error("--export needs --date")
        out = Path(a.out) if a.out else ROOT / "data" / ("orderflow_bars_%s.csv" % day.isoformat())
        try:
            bars = load_orderflow_bars_from_db(day, symbol_prefix=a.symbol_prefix)
        except Exception as exc:
            print("Export failed: %s" % type(exc).__name__, file=sys.stderr)
            return 1
        export_orderflow_bars_csv(bars, out)
        print("exported %d bars for %s -> %s" % (len(bars), day.isoformat(), out))

    if a.compare:
        if a.ours:
            ours = read_bars_csv(a.ours)
        elif day is not None:
            try:
                ours = load_orderflow_bars_from_db(day, symbol_prefix=a.symbol_prefix)
            except Exception as exc:
                print("Loading our bars failed: %s" % type(exc).__name__, file=sys.stderr)
                return 1
        else:
            p.error("--compare needs --ours or --date")
        try:
            res = compare_with_gocharting_csv(ours, a.compare)
        except (OSError, ValueError, csv.Error) as exc:
            print("Compare failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 1
        print(json.dumps(res, indent=2, default=str) if a.json else format_calibration_report(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
