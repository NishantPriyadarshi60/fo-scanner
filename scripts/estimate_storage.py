"""Estimate daily storage from one live chain fetch. No secrets printed."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.config import get_settings
from fo_scanner.providers.dhan_adapter import NIFTY, DhanAdapter


def main() -> int:
    settings = get_settings()
    print("Config:", settings.safe_summary())
    adapter = DhanAdapter(settings)
    expiry = adapter.expiry_list(NIFTY)[0]
    snap = adapter.option_chain(NIFTY, expiry)
    raw_bytes = len(json.dumps(snap.raw).encode("utf-8"))
    legs = len(snap.legs)
    est_leg_bytes = legs * 120
    session_hours = 6.5
    spacing = settings.chain_min_interval_sec
    calls = int((session_hours * 3600) / spacing)
    print(
        {
            "expiry": str(expiry),
            "underlying_ltp": snap.underlying_ltp,
            "legs": legs,
            "raw_json_kb": round(raw_bytes / 1024, 1),
            "calls_per_6_5h_at_spacing": calls,
            "est_GB_raw_per_day": round(calls * raw_bytes / 1e9, 2),
            "est_GB_raw_plus_legs_per_day": round(calls * (raw_bytes + est_leg_bytes) / 1e9, 2),
            "spacing_sec": spacing,
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
