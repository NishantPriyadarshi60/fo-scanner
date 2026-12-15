"""Run the option-chain recorder (Nifty-first).

Usage:
  python scripts/run_recorder.py              # continuous until Ctrl+C
  python scripts/run_recorder.py --cycles 1
  python scripts/run_recorder.py --cycles 5 --banknifty
  python scripts/run_recorder.py --with-tunnel   # also keeps the SSH tunnel alive (see README)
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
    parser.add_argument(
        "--with-tunnel",
        action="store_true",
        help="Also run the supervised SSH tunnel (SSL_TUNNELING_DB in .env) in this process. "
        "Standalone `python scripts/run_tunnel.py` in its own window is the recommended way.",
    )
    parser.add_argument(
        "--trust-new-host",
        action="store_true",
        help="With --with-tunnel, FIRST RUN ONLY: record an unknown SSH host key in known_hosts",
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
    tunnel = None
    if args.with_tunnel:
        from fo_scanner.tunnel.cli import start_background
        from fo_scanner.tunnel.credentials import build_config
        from fo_scanner.tunnel.errors import TunnelError

        try:
            tunnel_cfg = build_config()
            if tunnel_cfg.local_port != settings.db_port:
                print(
                    f"ERROR: tunnel local port {tunnel_cfg.local_port} (TUNNEL_LOCAL_PORT) != DB_PORT "
                    f"{settings.db_port}; the recorder would not use the tunnel. Fix .env."
                )
                return 2
            tunnel = start_background(trust_new_host=args.trust_new_host)
        except TunnelError as exc:
            print(f"ERROR: could not start SSH tunnel: {exc}")
            return 2
        print("SSH tunnel is up:", tunnel_cfg.describe())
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
    finally:
        if tunnel is not None:
            tunnel.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
