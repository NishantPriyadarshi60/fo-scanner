"""CLI: python -m fo_scanner.tunnel  /  scripts/run_tunnel.py."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import signal
import sys
from pathlib import Path

from fo_scanner.config import ROOT
from fo_scanner.tunnel.backoff import Backoff
from fo_scanner.tunnel.credentials import TunnelSettings, build_config
from fo_scanner.tunnel.errors import TunnelConfigError
from fo_scanner.tunnel.hostkeys import default_known_hosts
from fo_scanner.tunnel.redact import RedactFilter
from fo_scanner.tunnel.ssh_tunnel import ParamikoTunnel
from fo_scanner.tunnel.status import StatusFile
from fo_scanner.tunnel.supervisor import SupervisorOptions, TunnelSupervisor

LOG_FMT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging(log_file: Path | None, redact: RedactFilter, level: int = logging.INFO) -> None:
    root = logging.getLogger("fo_scanner.tunnel")
    root.setLevel(level)
    root.handlers.clear()
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8"))
    for h in handlers:
        h.setFormatter(logging.Formatter(LOG_FMT))
        h.addFilter(redact)
        root.addHandler(h)
    root.propagate = False
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    for h in handlers:  # paramiko warnings go to the same scrubbed handlers
        logging.getLogger("paramiko").addHandler(h)


def build_supervisor(args, redact: RedactFilter | None = None) -> TunnelSupervisor:
    redact = redact or RedactFilter()
    known_hosts = Path(args.known_hosts) if args.known_hosts else default_known_hosts()

    def load():
        cfg = build_config()
        redact.add(cfg.password.get_secret_value())
        return cfg

    def connect(cfg):
        return ParamikoTunnel.connect(cfg, known_hosts=known_hosts, trust_new_host=args.trust_new_host,
                                      keepalive=args.keepalive)

    return TunnelSupervisor(
        load, connect,
        options=SupervisorOptions(health_interval=args.health_interval, auth_backoff=args.auth_backoff,
                                  max_auth_failures=args.max_auth_failures),
        backoff=Backoff(),
        status=StatusFile(None if args.no_status else Path(args.status_file)),
        on_secret=redact.add,
    )


def make_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fo_scanner.tunnel", description="Supervised SSH tunnel to the database (auto-reconnect)")
    ap.add_argument("--trust-new-host", action="store_true",
                    help="FIRST RUN ONLY: record an unknown server host key in known_hosts (changed keys are always rejected)")
    ap.add_argument("--known-hosts", help="known_hosts file (default ~/.ssh/known_hosts)")
    ap.add_argument("--keepalive", type=int, default=15, help="SSH keepalive seconds (default 15)")
    ap.add_argument("--health-interval", type=float, default=10.0)
    ap.add_argument("--auth-backoff", type=float, default=300.0, help="seconds between logins after a rejected credential")
    ap.add_argument("--max-auth-failures", type=int, default=3,
                    help="then wait for the credential to change instead of retrying (0 = keep retrying every --auth-backoff)")
    ap.add_argument("--log-file", default=str(ROOT / "logs" / "tunnel.log"))
    ap.add_argument("--status-file", default=str(ROOT / "data" / "tunnel_status.json"))
    ap.add_argument("--no-status", action="store_true")
    ap.add_argument("--check-config", action="store_true", help="validate settings, print a non-secret summary, exit")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    redact = RedactFilter()
    setup_logging(None if args.check_config else Path(args.log_file), redact)
    log = logging.getLogger("fo_scanner.tunnel")
    try:
        cfg = build_config()
        redact.add(cfg.password.get_secret_value())
        s = TunnelSettings()  # type: ignore[call-arg]
    except TunnelConfigError as exc:
        log.critical("Cannot start: %s", exc)
        return 2
    summary = cfg.describe()
    if args.check_config:
        print("Tunnel config (no secrets):", summary)
        return 0
    if s.db_port is not None and s.db_port != cfg.local_port:
        log.warning("DB_PORT=%s differs from the tunnel's local port %s — the recorder will not use this tunnel",
                    s.db_port, cfg.local_port)
    log.info("Tunnel config (no secrets): %s", summary)
    sup = build_supervisor(args, redact)

    def _stop(signum, frame):  # noqa: ARG001
        logging.getLogger("fo_scanner.tunnel").info("Stop requested (signal %s)", signum)
        sup.stop()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass
    try:
        return sup.run()
    except KeyboardInterrupt:
        sup.stop()
        return 0


def start_background(*, trust_new_host: bool = False, known_hosts: str | None = None,
                     wait: float = 60.0, log_file: Path | None = None) -> TunnelSupervisor:
    """Run the supervisor in a daemon thread (used by `run_recorder.py --with-tunnel`).

    Blocks until the tunnel is up (up to `wait` seconds). Raises TunnelError with a
    non-secret message if the tunnel cannot come up (bad config, unknown host key, ...).
    """
    import threading

    from fo_scanner.tunnel.errors import TunnelError

    redact = RedactFilter()
    setup_logging(log_file or (ROOT / "logs" / "tunnel.log"), redact)
    try:
        redact.add(build_config().password.get_secret_value())
    except TunnelConfigError as exc:
        raise TunnelError(str(exc)) from None
    args = argparse.Namespace(known_hosts=known_hosts, trust_new_host=trust_new_host, keepalive=15,
                              health_interval=10.0, auth_backoff=300.0, max_auth_failures=3,
                              status_file=str(ROOT / "data" / "tunnel_status.json"), no_status=False)
    sup = build_supervisor(args, redact)
    thread = threading.Thread(target=sup.run, name="tunnel-supervisor", daemon=True)
    thread.start()
    deadline = wait
    while deadline > 0 and thread.is_alive():
        if sup.wait_until_up(min(1.0, deadline)):
            return sup
        deadline -= 1.0
    sup.stop()
    if not thread.is_alive():
        raise TunnelError(f"tunnel stopped during start-up (exit code {sup.exit_code}); see logs/tunnel.log")
    raise TunnelError(f"tunnel did not come up within {wait:.0f}s (state {sup.state}); see logs/tunnel.log")


if __name__ == "__main__":
    sys.exit(main())
