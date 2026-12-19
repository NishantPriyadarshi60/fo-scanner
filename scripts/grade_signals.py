"""Grade persisted orderflow signals and print a scorecard.

Usage:
  python scripts/grade_signals.py
  python scripts/grade_signals.py --dry-run
  python scripts/grade_signals.py --date 2026-12-21
  python scripts/grade_signals.py --regrade
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.orderflow.outcome_grader import grade_pending_signals  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Grade orderflow signals against same-day 1m bars")
    p.add_argument("--dry-run", action="store_true", help="Compute grades without writing them")
    p.add_argument("--date", type=str, default=None, help="Only grade signals from YYYY-MM-DD (IST)")
    p.add_argument("--symbol-prefix", default="NIFTY")
    p.add_argument("--regrade", action="store_true", help="Also re-grade already graded signals")
    p.add_argument("--json", action="store_true", help="Print full JSON instead of a summary")
    a = p.parse_args(argv)
    day = date.fromisoformat(a.date) if a.date else None
    try:
        res = grade_pending_signals(None, a.dry_run, a.symbol_prefix, day=day, regrade=a.regrade)
    except Exception as exc:  # keep output free of connection details
        print("Grading failed: %s" % type(exc).__name__, file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(res, indent=2, default=str))
        return 0
    sc = res["scorecard"]
    print("%s examined=%d updated=%d" % ("DRY-RUN" if a.dry_run else "GRADED", res["examined"], res["updated"]))
    print("scorecard: total=%d graded=%d pending=%d wins=%d losses=%d flat=%d expired_eod=%d win_rate=%s%% "
          "profit_factor=%s" % (sc["total_signals"], sc["graded"], sc["pending"], sc["wins"], sc["losses"],
                                sc["flat"], sc["expired_eod"], sc["win_rate_pct"], sc["profit_factor"]))
    for r in res["results"]:
        print("  %s %s %s -> %s (15m=%s 30m=%s 60m=%s)" % (
            r["signal_ts"], r["direction"], r["setup_type"], r["outcome_status"],
            r["ret_15m"], r["ret_30m"], r["ret_60m"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
