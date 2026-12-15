"""Stage A OI ablation (docs/OI_ABLATION_TEST.md) on expired-options history.

Usage:
  python scripts/run_stage_a_ablation.py --demo [--demo-signal 0.0] [--demo-days 30]
  python scripts/run_stage_a_ablation.py --input data/stage_a.json.gz [--futures futures.json]
      [--windows 5,15] [--horizons 5,15] [--band 5] [--placebo 300] [--bootstrap 1000]
      [--regime expiry_weekday=tue_expiry] [--json-out r.json] [--md-out r.md]

Output is an information test only: no probabilities, no direction words.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.ablation.pipeline import run_stage_a  # noqa: E402
from fo_scanner.ablation.report import to_markdown, write_report  # noqa: E402
from fo_scanner.ablation.runner import AblationConfig  # noqa: E402
from fo_scanner.providers.dhan_history import load_futures_bars, load_rolling_dataset  # noqa: E402


def _ints(s: str) -> list[int]:
    return [int(x) for x in s.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Stage A OI ablation (information test, dev set)")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--demo", action="store_true")
    src.add_argument("--input", help="normalized file from probe_rolling_option.py --save-out")
    ap.add_argument("--futures", help="normalized futures file (probe_futures_1m.py --save-out)")
    ap.add_argument("--demo-days", type=int, default=30)
    ap.add_argument("--demo-signal", type=float, default=0.0, help="0 = null world; >0 injects an OI effect")
    ap.add_argument("--windows", default="5,15")
    ap.add_argument("--horizons", default="5,15")
    ap.add_argument("--band", type=int, default=5)
    ap.add_argument("--min-train-days", type=int, default=10)
    ap.add_argument("--test-block-days", type=int, default=5)
    ap.add_argument("--bootstrap", type=int, default=1000)
    ap.add_argument("--placebo", type=int, default=300)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--regime", action="append", default=[], help="key=value filter, e.g. settlement=post_2026-12-07")
    ap.add_argument("--json-out")
    ap.add_argument("--md-out")
    a = ap.parse_args(argv)

    if a.demo:
        from fo_scanner.ablation.demo import demo_history

        ob, fb, meta = demo_history(a.demo_days, signal=a.demo_signal, band=a.band)
    else:
        ob, fb, meta = load_rolling_dataset(a.input)
        meta.setdefault("source", f"file:{Path(a.input).name}")
    if a.futures:
        fb, _ = load_futures_bars(a.futures)
    regime = dict(r.split("=", 1) for r in a.regime) or None
    cfg = AblationConfig(min_train_days=a.min_train_days, test_block_days=a.test_block_days,
                         bootstrap=a.bootstrap, placebo=a.placebo, seed=a.seed)
    rep = run_stage_a(ob, fb, meta=meta, windows=_ints(a.windows), horizons=_ints(a.horizons),
                      band=a.band, cfg=cfg, regime=regime)
    print(to_markdown(rep))
    write_report(rep, a.json_out, a.md_out)
    if a.json_out:
        print(f"JSON report → {a.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
