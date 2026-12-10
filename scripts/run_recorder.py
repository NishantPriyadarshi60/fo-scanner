"""Run the option-chain recorder (Nifty-first).

Usage:
  python scripts/run_recorder.py              # continuous until Ctrl+C
  python scripts/run_recorder.py --cycles 1
  python scripts/run_recorder.py --cycles 5 --banknifty
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.config import get_settings
from fo_scanner.db import ensure_schema
from fo_scanner.recorder.chain_recorder import ChainRecorder


def main() -> int:
    parser = argparse.ArgumentParser(description="F&O option-chain recorder")
    parser.add_argument(
        "--cycles",
        type=int,
        default=None,
        help="Stop after N cycles (default: run forever until Ctrl+C)",
    )
    parser.add_argument(
        "--banknifty",
        action="store_true",
        help="Also record Bank Nifty (default: Nifty only)",
    )
    parser.add_argument(
        "--expiries",
        type=int,
        default=2,
        help="Expiries per underlying (default 2)",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = get_settings()
    print("Config (no secrets):", settings.safe_summary())
    if args.cycles is None:
        print("Running continuously until Ctrl+C (pass --cycles N to limit).")
    ensure_schema(settings)

    recorder = ChainRecorder(
        settings,
        include_banknifty=args.banknifty,
        expiries_per_underlying=args.expiries,
    )
    try:
        recorder.run_loop(cycles=args.cycles)
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Stopped by user (Ctrl+C).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
