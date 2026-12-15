"""Run the local read-only dashboard.

Usage:
  python scripts/run_dashboard.py --demo          # synthetic data, no Postgres
  python scripts/run_dashboard.py                 # recorded data (read-only)
  python scripts/run_dashboard.py --port 8765 --host 127.0.0.1
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.dashboard.server import main

if __name__ == "__main__":
    raise SystemExit(main())
