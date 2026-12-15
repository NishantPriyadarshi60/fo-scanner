"""Paramiko-based local port forward (loopback only) + health probes.

Why paramiko directly (not `sshtunnel`): sshtunnel is thin glue over paramiko, has been
unmaintained and breaks on paramiko ≥ 4 (removed DSSKey), and we need our own host-key
policy, keyboard-interactive fallback and probes anyway. paramiko ships Windows wheels.
"""

from __future__ import annotations

import errno
import logging
import socket
import sys
import threading
from pathlib import Path
from typing import Callable

import paramiko
from pydantic import SecretStr

from fo_scanner.tunnel.credentials import TunnelConfig
from fo_scanner.tunnel.errors import (
    HostKeyChangedError,
    PortInUseError,
    TunnelAuthError,
    TunnelConnectError,
    UnknownHostKeyError,
)
from fo_scanner.tunnel.hostkeys import known_key_types, verify_host_key

log = logging.getLogger("fo_scanner.tunnel")
logging.getLogger("paramiko").setLevel(logging.WARNING)

PROBE_OK, PROBE_REMOTE_REFUSED, PROBE_DEAD = "ok", "remote_refused", "dead"


def _listener(port: int) -> socket.socket:
    """Bind 127.0.0.1:port exclusively. Raises PortInUseError."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((TunnelConfig.LOCAL_BIND, port))
        s.listen(32)
    except OSError as exc:
        s.close()
        if exc.errno in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
            raise PortInUseError(f"local port {port} is already in use") from None
        raise TunnelConnectError(f"cannot listen on local port {port} ({type(exc).__name__})") from None
    return s


def local_port_free(port: int) -> bool:
    try:
        _listener(port).close()
        return True
    except PortInUseError:
        return False


def tcp_accepts(port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((TunnelConfig.LOCAL_BIND, port), timeout=timeout):
            return True
    except OSError:
        return False


class _Forwarder:
    def __init__(self, transport: paramiko.Transport, listener: socket.socket, remote: tuple[str, int]):
        self.t, self.listener, self.remote = transport, listener, remote
        self.local_port = listener.getsockname()[1]
        self._stop = threading.Event()
        self._conns: set[socket.socket] = set()
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._accept_loop, name="tunnel-accept", daemon=True)
        self.thread.start()

    def _accept_loop(self) -> None:
        self.listener.settimeout(0.5)
        while not self._stop.is_set():
            try:
                client, addr = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client, addr), daemon=True).start()

    def _serve(self, client: socket.socket, addr) -> None:
        try:
            chan = self.t.open_channel("direct-tcpip", self.remote, addr, timeout=10)
        except Exception:
            client.close()  # remote refused / transport dead: client sees an immediate close
            return
        with self._lock:
            self._conns.add(client)

        def pump(src_read, dst_write, on_eof) -> None:
            try:
                while True:
                    data = src_read(32768)
                    if not data:
                        break
                    dst_write(data)
            except Exception:
                pass
            finally:
                on_eof()

        def close_both() -> None:
            for c in (chan, client):
                try:
                    c.close()
                except Exception:
                    pass
            with self._lock:
                self._conns.discard(client)

        t1 = threading.Thread(target=pump, args=(client.recv, chan.sendall, close_both), daemon=True)
        t2 = threading.Thread(target=pump, args=(chan.recv, client.sendall, close_both), daemon=True)
        t1.start()
        t2.start()

    def alive(self) -> bool:
        return self.thread.is_alive() and not self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.listener.shutdown(socket.SHUT_RDWR)  # wake a blocked accept() so the port is released now
        except OSError:
            pass
        try:
            self.listener.close()
        except OSError:
            pass
        if self.thread is not threading.current_thread():
            self.thread.join(2.0)
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            try:
                c.close()
            except OSError:
                pass


class ParamikoTunnel:
    """One live SSH session + local forward. Create with `ParamikoTunnel.connect`."""

    def __init__(self, cfg: TunnelConfig, transport: paramiko.Transport, fwd: _Forwarder):
        self.cfg, self._t, self._fwd = cfg, transport, fwd

    @property
    def local_port(self) -> int:
        return self._fwd.local_port

    @classmethod
    def connect(
        cls,
        cfg: TunnelConfig,
        *,
        known_hosts: Path,
        trust_new_host: bool = False,
        keepalive: int = 15,
        timeout: float = 15.0,
    ) -> "ParamikoTunnel":
        # Check the local port first so we never SSH in just to find it busy.
        probe = _listener(cfg.local_port)
        probe.close()
        sock = None
        transport = None
        try:
            try:
                sock = socket.create_connection((cfg.ssh_host, cfg.ssh_port), timeout=timeout)
            except OSError as exc:
                raise TunnelConnectError(f"cannot reach {cfg.ssh_host}:{cfg.ssh_port} ({type(exc).__name__})") from None
            transport = paramiko.Transport(sock)
            types = known_key_types(known_hosts, cfg.ssh_host, cfg.ssh_port)
            if types:
                preferred = getattr(transport, "_preferred_keys", None)
                if preferred:
                    types = [t for t in types if t in preferred] or types
                transport.get_security_options().key_types = types
            try:
                transport.start_client(timeout=timeout)
            except (paramiko.SSHException, EOFError, OSError) as exc:
                raise TunnelConnectError(f"SSH handshake failed ({type(exc).__name__})") from None
            verify_host_key(known_hosts, cfg.ssh_host, cfg.ssh_port, transport.get_remote_server_key(),
                            trust_new=trust_new_host)
            _authenticate(transport, cfg.ssh_user, cfg.password)
            transport.set_keepalive(keepalive)
            listener = _listener(cfg.local_port)
            fwd = _Forwarder(transport, listener, (cfg.remote_host, cfg.remote_port))
            return cls(cfg, transport, fwd)
        except BaseException:
            if transport is not None:
                transport.close()
            elif sock is not None:
                sock.close()
            raise

    # --- health -----------------------------------------------------------------
    def is_alive(self) -> bool:
        return bool(self._t.is_active() and self._t.is_authenticated() and self._fwd.alive())

    def probe_remote(self, timeout: float = 6.0) -> str:
        """Open (and immediately close) a channel to the remote DB port through the SSH session."""
        try:
            chan = self._t.open_channel(
                "direct-tcpip", (self.cfg.remote_host, self.cfg.remote_port), ("127.0.0.1", 0), timeout=timeout
            )
        except paramiko.ChannelException:
            return PROBE_REMOTE_REFUSED  # SSH is fine; the server refused to reach the DB port
        except Exception:
            return PROBE_DEAD
        try:
            chan.close()
        except Exception:
            pass
        return PROBE_OK

    def tcp_check(self, timeout: float = 2.0) -> bool:
        return tcp_accepts(self.local_port, timeout)

    def close(self) -> None:
        self._fwd.stop()
        try:
            self._t.close()
        except Exception:
            pass


def _authenticate(transport: paramiko.Transport, user: str, password: SecretStr) -> None:
    pw = password.get_secret_value()
    try:
        try:
            transport.auth_password(user, pw, fallback=False)
        except paramiko.BadAuthenticationType as exc:
            if "keyboard-interactive" in (exc.allowed_types or []):
                transport.auth_interactive(user, lambda title, instr, prompts: [pw for _ in prompts])
            else:
                raise TunnelAuthError("server does not accept password authentication") from None
    except paramiko.AuthenticationException:
        raise TunnelAuthError("server rejected the credential") from None
    except (paramiko.SSHException, EOFError, OSError) as exc:
        if isinstance(exc, TunnelAuthError):
            raise
        raise TunnelConnectError(f"connection lost during authentication ({type(exc).__name__})") from None
    finally:
        pw = ""  # noqa: F841
    if not transport.is_authenticated():
        raise TunnelAuthError("server rejected the credential")


Connector = Callable[..., ParamikoTunnel]
