"""Real paramiko client ↔ in-process paramiko server (fake credentials only)."""

import logging
import socket
import threading
import time
from pathlib import Path

import pytest
from pydantic import SecretStr

from fo_scanner.tunnel.backoff import Backoff
from fo_scanner.tunnel.credentials import TunnelConfig
from fo_scanner.tunnel.errors import (
    HostKeyChangedError, PortInUseError, TunnelAuthError, TunnelConnectError, UnknownHostKeyError,
)
from fo_scanner.tunnel.hostkeys import append_known_host, verify_host_key
from fo_scanner.tunnel.ssh_tunnel import PROBE_OK, PROBE_REMOTE_REFUSED, ParamikoTunnel
from fo_scanner.tunnel.supervisor import SupervisorOptions, TunnelSupervisor
from ssh_test_server import EchoServer, FakeSSHServer, free_port

PW = "fake-Integration-pw-42"


@pytest.fixture
def env(tmp_path):
    echo = EchoServer()
    srv = FakeSSHServer(password=PW, backend_port=echo.port)
    kh = tmp_path / ".ssh" / "known_hosts"
    kh.parent.mkdir()
    kh.write_text("other.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAK\n")
    cfg = TunnelConfig("127.0.0.1", srv.port, "tester", free_port(), "127.0.0.1", 5432, SecretStr(PW))
    yield cfg, srv, echo, kh
    srv.close()
    echo.close()


def roundtrip(port, payload=b"ping-123"):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.settimeout(5)
        s.sendall(payload)
        got = b""
        while len(got) < len(payload):
            chunk = s.recv(1024)
            if not chunk:
                break
            got += chunk
        return got


def wait_for(pred, timeout=20.0, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def trust(srv, kh):
    kh.write_text(kh.read_text() + srv.known_hosts_line())


def test_forward_works_with_known_host_and_loopback_only(env):
    cfg, srv, echo, kh = env
    trust(srv, kh)
    t = ParamikoTunnel.connect(cfg, known_hosts=kh)
    try:
        assert roundtrip(cfg.local_port) == b"ping-123"
        assert t.is_alive() and t.probe_remote() == PROBE_OK and t.tcp_check()
        assert t._fwd.listener.getsockname()[0] == "127.0.0.1"
    finally:
        t.close()
    assert not t.is_alive()


def test_wrong_password_is_auth_error_without_leaking(env, caplog):
    cfg, srv, echo, kh = env
    trust(srv, kh)
    bad = TunnelConfig(cfg.ssh_host, cfg.ssh_port, cfg.ssh_user, cfg.local_port, "127.0.0.1", 5432,
                       SecretStr("wrong-FAKE-pw-999"))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(TunnelAuthError) as ei:
            ParamikoTunnel.connect(bad, known_hosts=kh)
    assert "wrong-FAKE-pw-999" not in caplog.text and "wrong-FAKE-pw-999" not in str(ei.value)
    assert "wrong-FAKE-pw-999" not in repr(ei.value) and ei.value.__cause__ is None
    assert srv.auth_attempts == 1


def test_unknown_host_rejected_then_trusted_and_recorded(env):
    cfg, srv, echo, kh = env
    with pytest.raises(UnknownHostKeyError):
        ParamikoTunnel.connect(cfg, known_hosts=kh)
    before = kh.read_text()
    t = ParamikoTunnel.connect(cfg, known_hosts=kh, trust_new_host=True)
    t.close()
    after = kh.read_text()
    assert after.startswith(before) and srv.host_key.get_base64() in after   # appended, file not rewritten
    t2 = ParamikoTunnel.connect(cfg, known_hosts=kh)                          # now accepted without the flag
    t2.close()


def test_changed_host_key_always_rejected_even_with_trust_flag(env):
    cfg, srv, echo, kh = env
    other = FakeSSHServer(password=PW)
    try:
        kh.write_text(kh.read_text() + other.known_hosts_line(f"[127.0.0.1]:{srv.port}"))  # wrong key on file
        with pytest.raises(HostKeyChangedError):
            ParamikoTunnel.connect(cfg, known_hosts=kh, trust_new_host=True)
    finally:
        other.close()


def test_verify_host_key_unit(tmp_path, env):
    cfg, srv, echo, kh = env
    path = tmp_path / "kh2"
    with pytest.raises(UnknownHostKeyError):
        verify_host_key(path, "h", 22, srv.host_key, trust_new=False)
    assert verify_host_key(path, "h", 22, srv.host_key, trust_new=True) == "added"
    assert verify_host_key(path, "h", 22, srv.host_key, trust_new=False) == "known"


def test_local_port_in_use_detected_before_ssh(env):
    cfg, srv, echo, kh = env
    trust(srv, kh)
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", cfg.local_port))
    blocker.listen(1)
    try:
        with pytest.raises(PortInUseError):
            ParamikoTunnel.connect(cfg, known_hosts=kh)
        assert srv.auth_attempts == 0   # never even logged in
    finally:
        blocker.close()


def test_unreachable_ssh_server_is_connect_error(env):
    cfg, srv, echo, kh = env
    dead = TunnelConfig("127.0.0.1", free_port(), "tester", cfg.local_port, "127.0.0.1", 5432, SecretStr(PW))
    with pytest.raises(TunnelConnectError):
        ParamikoTunnel.connect(dead, known_hosts=kh, timeout=2)


def test_remote_refused_reported_as_such(env):
    cfg, srv, echo, kh = env
    trust(srv, kh)
    srv.refuse_ports.add(cfg.remote_port)
    t = ParamikoTunnel.connect(cfg, known_hosts=kh)
    try:
        assert t.probe_remote() == PROBE_REMOTE_REFUSED and t.is_alive()
    finally:
        t.close()


def test_supervisor_reconnects_after_connection_killed(env, caplog):
    cfg, srv, echo, kh = env
    trust(srv, kh)
    sup = TunnelSupervisor(
        lambda: cfg,
        lambda c: ParamikoTunnel.connect(c, known_hosts=kh, keepalive=1),
        options=SupervisorOptions(health_interval=0.1, probe_timeout=2, auth_backoff=1),
        backoff=Backoff(schedule=(0.1, 0.2), jitter=0.0),
    )
    th = threading.Thread(target=sup.run, daemon=True)
    with caplog.at_level(logging.INFO, logger="fo_scanner.tunnel"):
        th.start()
        assert sup.wait_until_up(15)
        assert roundtrip(cfg.local_port) == b"ping-123"
        srv.kill_connections()                                    # "client_loop: send disconnect: Connection reset"
        assert wait_for(lambda: sup.state != "UP")
        assert wait_for(lambda: sup.state == "UP" and sup.total_connects == 2)
        assert roundtrip(cfg.local_port, b"after-reconnect") == b"after-reconnect"
        # SSH server unreachable for a while, then returns
        srv.accepting = False
        srv.kill_connections()
        assert wait_for(lambda: sup.state in ("DOWN", "CONNECTING"))
        time.sleep(0.5)
        srv.accepting = True
        assert wait_for(lambda: sup.state == "UP" and sup.total_connects == 3)
        assert roundtrip(cfg.local_port) == b"ping-123"
        sup.stop()
        th.join(10)
    assert not th.is_alive() and sup.state == "STOPPED"
    assert PW not in caplog.text and "restored after" in caplog.text
    # clean shutdown released the local port
    s = socket.socket(); s.bind(("127.0.0.1", cfg.local_port)); s.close()


def test_supervisor_wrong_password_one_attempt_then_waits(env):
    cfg, srv, echo, kh = env
    trust(srv, kh)
    bad = TunnelConfig(cfg.ssh_host, cfg.ssh_port, cfg.ssh_user, cfg.local_port, "127.0.0.1", 5432, SecretStr("nope-FAKE"))
    sup = TunnelSupervisor(lambda: bad, lambda c: ParamikoTunnel.connect(c, known_hosts=kh),
                           options=SupervisorOptions(auth_backoff=600, max_auth_failures=3))
    th = threading.Thread(target=sup.run, daemon=True)
    th.start()
    assert wait_for(lambda: sup.state == "AUTH_FAILED")
    time.sleep(0.5)
    assert srv.auth_attempts == 1       # long backoff: not hammering the server
    sup.stop()
    th.join(5)
    assert not th.is_alive()


def test_supervisor_survives_manual_tunnel_then_takes_over(env):
    cfg, srv, echo, kh = env
    trust(srv, kh)
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", cfg.local_port))
    blocker.listen(1)
    sup = TunnelSupervisor(lambda: cfg, lambda c: ParamikoTunnel.connect(c, known_hosts=kh),
                           options=SupervisorOptions(port_busy_poll=0.2, health_interval=0.2))
    th = threading.Thread(target=sup.run, daemon=True)
    th.start()
    assert wait_for(lambda: sup.state == "PORT_BUSY")
    assert srv.auth_attempts == 0
    blocker.close()
    assert sup.wait_until_up(15)
    assert roundtrip(cfg.local_port) == b"ping-123"
    sup.stop()
    th.join(10)


def test_cli_main_runs_and_stops_on_signal(env, tmp_path, monkeypatch):
    """End-to-end through the CLI with a fake .env-style environment (no real .env)."""
    import os, signal
    from fo_scanner.tunnel import cli

    cfg, srv, echo, kh = env
    trust(srv, kh)
    monkeypatch.setenv("SSL_TUNNELING_DB", f"tester:{PW}@127.0.0.1:{srv.port}")
    monkeypatch.setenv("TUNNEL_LOCAL_PORT", str(cfg.local_port))
    monkeypatch.setenv("TUNNEL_REMOTE_PORT", "5432")
    monkeypatch.setenv("TUNNEL_REMOTE_HOST", "127.0.0.1")   # pin: a real .env must not influence the test
    monkeypatch.chdir(tmp_path)
    log_file, status = tmp_path / "logs" / "tunnel.log", tmp_path / "data" / "tunnel_status.json"
    result = {}
    holder = {}
    orig = cli.build_supervisor

    def spy(args, redact=None):
        holder["sup"] = orig(args, redact)
        return holder["sup"]

    monkeypatch.setattr(cli, "build_supervisor", spy)
    monkeypatch.setattr(cli.signal, "signal", lambda *a, **k: None)   # not in main thread
    th = threading.Thread(target=lambda: result.setdefault("rc", cli.main(
        ["--known-hosts", str(kh), "--log-file", str(log_file), "--status-file", str(status), "--health-interval", "0.2"])),
        daemon=True)
    th.start()
    assert wait_for(lambda: "sup" in holder and holder["sup"].state == "UP", 20)
    assert roundtrip(cfg.local_port) == b"ping-123"
    holder["sup"].stop()
    th.join(10)
    assert result["rc"] == 0
    text = log_file.read_text()
    assert "Tunnel UP" in text and PW not in text and PW not in status.read_text()
    logging.getLogger("fo_scanner.tunnel").handlers.clear()


def test_start_background_for_recorder_with_tunnel(env, tmp_path, monkeypatch):
    from fo_scanner.tunnel import cli
    from fo_scanner.tunnel.errors import TunnelError

    cfg, srv, echo, kh = env
    trust(srv, kh)
    for k, v in {"TUNNEL_LOCAL_PORT": str(cfg.local_port), "TUNNEL_REMOTE_PORT": "5432", "TUNNEL_REMOTE_HOST": "127.0.0.1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("SSL_TUNNELING_DB", "")
    with pytest.raises(TunnelError):                                  # not configured → clear failure, no hang
        cli.start_background(known_hosts=str(kh), wait=3, log_file=tmp_path / "t.log")
    monkeypatch.setenv("SSL_TUNNELING_DB", f"tester:{PW}@127.0.0.1:{srv.port}")
    sup = cli.start_background(known_hosts=str(kh), wait=20, log_file=tmp_path / "t.log")
    try:
        assert roundtrip(cfg.local_port) == b"ping-123"
    finally:
        sup.stop()
        wait_for(lambda: sup.state == "STOPPED")
    assert PW not in (tmp_path / "t.log").read_text()
    logging.getLogger("fo_scanner.tunnel").handlers.clear()
    logging.getLogger("paramiko").handlers.clear()
