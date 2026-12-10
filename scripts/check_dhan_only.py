"""Verify Dhan Data API without touching the database. No secrets printed."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.config import get_settings
from fo_scanner.providers.dhan_adapter import NIFTY, DhanAdapter


def main() -> int:
    settings = get_settings()
    print("Config (no secrets):", settings.safe_summary())
    adapter = DhanAdapter(settings)
    expiries = adapter.expiry_list(NIFTY)
    print(f"NIFTY expiries: count={len(expiries)} next={expiries[:4]}")
    if not expiries:
        print("No expiries returned — check Data API subscription / token.")
        return 1
    snap = adapter.option_chain(NIFTY, expiries[0])
    print(
        f"Chain ok: expiry={snap.expiry} ltp={snap.underlying_ltp} "
        f"legs={len(snap.legs)} strikes≈{len({leg.strike for leg in snap.legs})}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
