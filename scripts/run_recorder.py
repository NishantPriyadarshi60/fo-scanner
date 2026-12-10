"""Run the option-chain recorder (Nifty-first).

Usage:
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
    parser.add_argument("--cycles", type=int, default=1, help="Number of capture cycles")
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
    ensure_schema(settings)

    recorder = ChainRecorder(
        settings,
        include_banknifty=args.banknifty,
        expiries_per_underlying=args.expiries,
    )
    recorder.run_loop(cycles=args.cycles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
