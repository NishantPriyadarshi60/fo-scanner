"""Run the supervised SSH tunnel to the database.

  python scripts/run_tunnel.py                    # normal
  python scripts/run_tunnel.py --trust-new-host   # first run only, if the server key is not in known_hosts
  python scripts/run_tunnel.py --check-config     # validate .env settings (prints no secrets)

Credential: SSL_TUNNELING_DB in .env (see .env.example). Logs: logs/tunnel.log, status: data/tunnel_status.json.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fo_scanner.tunnel.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
