"""Tunnel supervisor: connect, watch, reconnect with backoff; careful with auth failures.

States: STARTING, CONNECTING, UP, DEGRADED (SSH ok, remote DB port refused), DOWN (backing off),
PORT_BUSY, AUTH_FAILED (long backoff), AUTH_BLOCKED (waiting for the credential to change),
FATAL (unknown/changed host key, bad config), STOPPED.
All collaborators are injectable so the loop is testable without sleeping or a network.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from fo_scanner.market_calendar import now_ist
from fo_scanner.tunnel.backoff import Backoff
from fo_scanner.tunnel.credentials import TunnelConfig
from fo_scanner.tunnel.errors import (
    HostKeyChangedError,
    PortInUseError,
    TunnelAuthError,
    TunnelConfigError,
    TunnelConnectError,
    UnknownHostKeyError,
)
from fo_scanner.tunnel.ssh_tunnel import PROBE_DEAD, PROBE_OK, PROBE_REMOTE_REFUSED, local_port_free, tcp_accepts
from fo_scanner.tunnel.status import StatusFile

log = logging.getLogger("fo_scanner.tunnel")

STARTING, CONNECTING, UP, DEGRADED, DOWN = "STARTING", "CONNECTING", "UP", "DEGRADED", "DOWN"
PORT_BUSY, AUTH_FAILED, AUTH_BLOCKED, FATAL, STOPPED = "PORT_BUSY", "AUTH_FAILED", "AUTH_BLOCKED", "FATAL", "STOPPED"


@dataclass
class SupervisorOptions:
    health_interval: float = 10.0
    auth_backoff: float = 300.0
    max_auth_failures: int = 3          # then wait for the credential to change (0 = never block)
    auth_blocked_poll: float = 30.0
    port_busy_poll: float = 15.0
    stable_after: float = 60.0          # uptime that resets the reconnect backoff
    probe_failures_to_drop: int = 2
    probe_timeout: float = 6.0


def _fmt_dur(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60}m{sec % 60:02d}s" if sec >= 60 else f"{sec}s"


class TunnelSupervisor:
    def __init__(
        self,
        load_config: Callable[[], TunnelConfig],
        connect: Callable[[TunnelConfig], object],
        *,
        options: SupervisorOptions | None = None,
        backoff: Backoff | None = None,
        status: StatusFile | None = None,
        clock: Callable[[], float] = time.monotonic,
        wait: Optional[Callable[[float], bool]] = None,
        port_free: Callable[[int], bool] = local_port_free,
        tcp_ok: Callable[[int], bool] = tcp_accepts,
        on_secret: Callable[[str], None] | None = None,
    ) -> None:
        self.load_config, self.connect = load_config, connect
        self.opt = options or SupervisorOptions()
        self.backoff = backoff or Backoff()
        self.status = status or StatusFile(None)
        self.clock = clock
        self.stop_event = threading.Event()
        self._wait = wait or self._default_wait
        self.port_free, self.tcp_ok = port_free, tcp_ok
        self.on_secret = on_secret
        self.state = STARTING
        self.exit_code = 0
        self.attempts = 0              # attempts in the current outage
        self.total_connects = 0
        self.down_since: float | None = None
        self.last_error = ""
        self._auth_failures = 0
        self._auth_fp: str | None = None
        self._up_event = threading.Event()
        self._handle = None
        self._cfg: TunnelConfig | None = None

    # ---- public --------------------------------------------------------------
    def stop(self) -> None:
        self.stop_event.set()

    def wait_until_up(self, timeout: float) -> bool:
        return self._up_event.wait(timeout)

    def run(self) -> int:
        log.info("Tunnel supervisor started")
        try:
            while not self.stop_event.is_set():
                self._iteration()
        finally:
            self._close_handle()
            self._set(STOPPED)
            log.info("Tunnel supervisor stopped")
        return self.exit_code

    # ---- internals -------------------------------------------------------------
    def _default_wait(self, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while not self.stop_event.is_set():
            left = end - time.monotonic()
            if left <= 0:
                break
            self.stop_event.wait(min(left, 0.5))
        return self.stop_event.is_set()

    def _sleep(self, seconds: float) -> None:
        if self._wait(seconds):
            self.stop_event.set()

    def _set(self, state: str, **extra) -> None:
        self.state = state
        cfg = self._cfg
        self.status.write(
            {
                "state": state,
                "attempts_in_outage": self.attempts,
                "total_connects": self.total_connects,
                "down_for_seconds": None if self.down_since is None else round(self.clock() - self.down_since, 1),
                "last_error": self.last_error,
                "target": cfg.describe() if cfg else None,
                **extra,
            }
        )

    def _mark_down(self) -> None:
        if self.down_since is None:
            self.down_since = self.clock()

    def _close_handle(self) -> None:
        h, self._handle = self._handle, None
        if h is not None:
            try:
                h.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        self._up_event.clear()

    def _iteration(self) -> None:
        try:
            cfg = self.load_config()
        except TunnelConfigError as exc:
            self._fatal(f"configuration error: {exc}", 2)
            return
        self._cfg = cfg
        if self.on_secret:
            self.on_secret(cfg.password.get_secret_value())

        fp = cfg.fingerprint()
        if self.state == AUTH_BLOCKED and fp == self._auth_fp:
            self._sleep(self.opt.auth_blocked_poll)
            return
        if fp != self._auth_fp:
            if self._auth_fp is not None and self._auth_failures:
                log.info("SSH credential in the environment/.env changed; retrying")
            self._auth_failures = 0

        if not self.port_free(cfg.local_port):
            self._port_busy(cfg)
            return

        self.attempts += 1
        self._mark_down()
        self._set(CONNECTING)
        log.info("Connecting %s (attempt %d)", cfg.describe()["ssh"], self.attempts)
        try:
            handle = self.connect(cfg)
        except TunnelAuthError as exc:
            self._auth_failure(cfg, fp, exc)
            return
        except (UnknownHostKeyError, HostKeyChangedError) as exc:
            self._fatal(str(exc), 3 if isinstance(exc, UnknownHostKeyError) else 4)
            return
        except PortInUseError:
            self._port_busy(cfg)
            return
        except TunnelConnectError as exc:
            self._connect_failed(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - never crash the supervisor, never print args
            self._connect_failed(f"unexpected {type(exc).__name__}")
            return
        self._auth_failures = 0
        self._auth_fp = fp
        self._handle = handle
        self.total_connects += 1
        outage = None if self.down_since is None else self.clock() - self.down_since
        log.info(
            "Tunnel UP: %s%s",
            cfg.describe()["forward"],
            f" (restored after {_fmt_dur(outage)} outage, {self.attempts} attempt(s))" if self.total_connects > 1 and outage is not None else "",
        )
        up_at = self.clock()
        self.attempts, self.down_since, self.last_error = 0, None, ""
        self._up_event.set()
        self._set(UP, since=now_ist().isoformat())
        self._monitor(handle, up_at)

    def _monitor(self, handle, up_at: float) -> None:
        bad, degraded = 0, False
        while not self.stop_event.is_set():
            self._sleep(self.opt.health_interval)
            if self.stop_event.is_set():
                return
            reason = None
            if not handle.is_alive():
                reason = "SSH transport is no longer active"
            else:
                result = handle.probe_remote(self.opt.probe_timeout)
                if result == PROBE_DEAD:
                    bad += 1
                    if bad >= self.opt.probe_failures_to_drop:
                        reason = "SSH session stopped responding (keepalive/probe failed)"
                elif not handle.tcp_check():
                    bad += 1
                    if bad >= self.opt.probe_failures_to_drop:
                        reason = "local forwarded port stopped accepting connections"
                else:
                    bad = 0
                    now_degraded = result == PROBE_REMOTE_REFUSED
                    if now_degraded and not degraded:
                        log.warning("SSH is up but the remote DB port refused the probe (database down?). Not reconnecting.")
                        self._set(DEGRADED)
                    elif degraded and not now_degraded:
                        log.info("Remote DB port reachable through the tunnel again")
                        self._set(UP)
                    degraded = now_degraded
            if reason:
                uptime = self.clock() - up_at
                log.warning("Tunnel DOWN after %s up: %s", _fmt_dur(uptime), reason)
                self._close_handle()
                self.last_error = reason
                self._mark_down()
                if uptime >= self.opt.stable_after:
                    self.backoff.reset()
                delay = self.backoff.next_delay()
                self._set(DOWN, next_retry_in=round(delay, 1))
                log.info("Reconnecting in %.1fs", delay)
                self._sleep(delay)
                return

    def _connect_failed(self, msg: str) -> None:
        self.last_error = msg
        delay = self.backoff.next_delay()
        log.warning("Connect failed: %s. Retrying in %.1fs (attempt %d so far, down %s)",
                    msg, delay, self.attempts, _fmt_dur(self.clock() - (self.down_since or self.clock())))
        self._set(DOWN, next_retry_in=round(delay, 1))
        self._sleep(delay)

    def _auth_failure(self, cfg: TunnelConfig, fp: str, exc: Exception) -> None:
        self._auth_failures += 1
        self._auth_fp = fp
        self.last_error = "authentication rejected"
        blocked = self.opt.max_auth_failures and self._auth_failures >= self.opt.max_auth_failures
        log.error(
            "AUTHENTICATION FAILED for %s: %s. The SSL_TUNNELING_DB credential looks wrong — fix it in .env. "
            "Not retrying quickly to avoid locking the account.",
            cfg.describe()["ssh"], exc,
        )
        if blocked:
            log.error(
                "%d failed logins in a row: pausing until SSL_TUNNELING_DB / TUNNEL_* changes (checked every %ds).",
                self._auth_failures, int(self.opt.auth_blocked_poll),
            )
            self._set(AUTH_BLOCKED)
            self._sleep(self.opt.auth_blocked_poll)
        else:
            log.info("Next login attempt in %s", _fmt_dur(self.opt.auth_backoff))
            self._set(AUTH_FAILED, next_retry_in=self.opt.auth_backoff)
            self._sleep(self.opt.auth_backoff)

    def _port_busy(self, cfg: TunnelConfig) -> None:
        if self.state != PORT_BUSY:
            listening = self.tcp_ok(cfg.local_port)
            log.error(
                "Local port %d is already in use%s. If this is your manual `ssh -L` tunnel, leave it or close it; "
                "the supervisor will take over when the port is free. Re-checking every %ds.",
                cfg.local_port,
                " (something is accepting connections there — probably another tunnel)" if listening else "",
                int(self.opt.port_busy_poll),
            )
            self.last_error = f"local port {cfg.local_port} in use"
            self._mark_down()
            self._set(PORT_BUSY)
        self._sleep(self.opt.port_busy_poll)

    def _fatal(self, msg: str, code: int) -> None:
        log.critical("%s", msg)
        self.last_error = msg[:300]
        self.exit_code = code
        self._set(FATAL)
        self.stop_event.set()
