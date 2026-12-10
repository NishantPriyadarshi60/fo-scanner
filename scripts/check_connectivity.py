"""Verify DB + Dhan auth without printing secrets."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.config import get_settings
from fo_scanner.db import ensure_schema, ping
from fo_scanner.providers.dhan_adapter import NIFTY, DhanAdapter


def main() -> int:
    settings = get_settings()
    print("Config (no secrets):", settings.safe_summary())

    print("DB ping...", end=" ")
    print(ping(settings))

    print("Applying schema...", end=" ")
    ensure_schema(settings)
    print("ok")

    print("Dhan expiry_list(NIFTY)...", end=" ")
    adapter = DhanAdapter(settings)
    expiries = adapter.expiry_list(NIFTY)
    print(f"ok count={len(expiries)} next={expiries[:3]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
