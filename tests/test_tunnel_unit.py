import logging
import threading

import pytest
from pydantic import SecretStr

from fo_scanner.tunnel.backoff import Backoff
from fo_scanner.tunnel.credentials import TunnelConfig, TunnelSettings, build_config, parse_credential
from fo_scanner.tunnel.errors import (
    HostKeyChangedError,
    PortInUseError,
    TunnelAuthError,
    TunnelConfigError,
    TunnelConnectError,
    UnknownHostKeyError,
)
from fo_scanner.tunnel.redact import RedactFilter
from fo_scanner.tunnel.ssh_tunnel import PROBE_DEAD, PROBE_OK, PROBE_REMOTE_REFUSED
from fo_scanner.tunnel.supervisor import (
    AUTH_BLOCKED, AUTH_FAILED, DEGRADED, DOWN, FATAL, PORT_BUSY, UP,
    SupervisorOptions, TunnelSupervisor,
)

SECRET = "Zx!9-fake-Secret_pw"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    import os
    for k in list(os.environ):
        if k == "SSL_TUNNELING_DB" or k.startswith("TUNNEL_"):
            monkeypatch.delenv(k)


def settings(**env):
    base = {"SSL_TUNNELING_DB": SECRET}
    base.update(env)
    return TunnelSettings(_env_file=None, **base)


# ---------------------------------------------------------------- parsing
def test_format_a_password_only_uses_defaults():
    cfg = build_config(settings())
    assert (cfg.ssh_host, cfg.ssh_user, cfg.ssh_port) == ("189.72.181.90", "seleric_admin", 22)
    assert (cfg.local_port, cfg.remote_host, cfg.remote_port) == (15432, "127.0.0.1", 5432)
    assert cfg.credential_format == "password" and cfg.password.get_secret_value() == SECRET


def test_format_a_overrides():
    cfg = build_config(settings(TUNNEL_SSH_HOST="h.example", TUNNEL_SSH_USER="u", TUNNEL_SSH_PORT="2200",
                                TUNNEL_LOCAL_PORT="16000", TUNNEL_REMOTE_HOST="10.0.0.5", TUNNEL_REMOTE_PORT="5433"))
    assert (cfg.ssh_host, cfg.ssh_user, cfg.ssh_port, cfg.local_port, cfg.remote_host, cfg.remote_port) == \
        ("h.example", "u", 2200, 16000, "10.0.0.5", 5433)


@pytest.mark.parametrize("raw,user,pw,host,port", [
    ("bob:s3cret@10.1.2.3", "bob", "s3cret", "10.1.2.3", None),
    ("bob:s3cret@10.1.2.3:2222", "bob", "s3cret", "10.1.2.3", 2222),
    ("ssh://bob:s3cret@db.example.com:22", "bob", "s3cret", "db.example.com", 22),
    ("bob:p@ss:w0rd@host.example", "bob", "p@ss:w0rd", "host.example", None),   # last @ splits host
    ("bob:100%25x@host", "bob", "100%25x", "host", None),                       # no %-decoding
])
def test_format_b_uri(raw, user, pw, host, port):
    u, p, h, prt, fmt = parse_credential(raw)
    assert (u, p, h, prt, fmt) == (user, pw, host, port, "uri")


def test_format_b_overrides_tunnel_ssh_settings():
    cfg = build_config(settings(SSL_TUNNELING_DB="bob:pw1234@1.2.3.4:2022", TUNNEL_SSH_HOST="x", TUNNEL_SSH_USER="y"))
    assert (cfg.ssh_user, cfg.ssh_host, cfg.ssh_port, cfg.credential_format) == ("bob", "1.2.3.4", 2022, "uri")


@pytest.mark.parametrize("raw", ["plainpassword", "has@at-sign", "user@host", "a b:c", "pa:ss"])
def test_plain_passwords_stay_plain_in_auto_mode(raw):
    assert parse_credential(raw)[4] == "password" and parse_credential(raw)[1] == raw


def test_forced_modes():
    assert parse_credential("a:b@c.example", "password")[1] == "a:b@c.example"
    with pytest.raises(TunnelConfigError):
        parse_credential("justpassword", "uri")


def test_bad_port_and_empty_and_missing_do_not_leak_value():
    with pytest.raises(TunnelConfigError) as ei:
        parse_credential("bob:leakme-PW@host:99999")
    assert "leakme" not in str(ei.value)
    with pytest.raises(TunnelConfigError):
        parse_credential("")
    with pytest.raises(TunnelConfigError):
        build_config(TunnelSettings(_env_file=None))


def test_dotenv_file_is_read_through_settings_loader(tmp_path):
    env = tmp_path / "fake.env"
    env.write_text(f"SSL_TUNNELING_DB={SECRET}\nSOMETHING_ELSE=1\nTUNNEL_LOCAL_PORT=15999\n", encoding="utf-8")
    cfg = build_config(TunnelSettings(_env_file=str(env)))
    assert cfg.password.get_secret_value() == SECRET and cfg.local_port == 15999


def test_unrelated_settings_ignore_the_new_env_var(tmp_path, monkeypatch):
    # the recorder's own Settings must not choke on SSL_TUNNELING_DB / TUNNEL_* keys
    from fo_scanner.config import Settings
    env = tmp_path / "fake.env"
    env.write_text(f"SSL_TUNNELING_DB={SECRET}\nDHAN_CLIENT_ID=1\nDHAN_ACCESS_TOKEN=t\nDB_HOST=h\nDB_PORT=1\n"
                   "DB_NAME=n\nDB_USER=u\nDB_PASSWORD=p\nTUNNEL_LOCAL_PORT=1\n", encoding="utf-8")
    s = Settings(_env_file=str(env))
    assert s.db_port == 1 and SECRET not in repr(s.safe_summary())


# ---------------------------------------------------------------- secret hygiene
def test_secret_never_in_repr_str_summary_or_exceptions():
    cfg = build_config(settings())
    for text in (repr(cfg), str(cfg), repr(cfg.describe()), repr(cfg.password), str(cfg.password), repr(settings())):
        assert SECRET not in text
    assert cfg.fingerprint() != SECRET and SECRET not in cfg.fingerprint()


def test_redact_filter_scrubs_messages_args_and_tracebacks():
    rf = RedactFilter([SECRET])
    rec = logging.LogRecord("x", logging.ERROR, "f", 1, "pw=%s", (SECRET,), None)
    assert rf.filter(rec) and SECRET not in rec.getMessage()
    try:
        raise RuntimeError(f"boom {SECRET}")
    except RuntimeError:
        import sys
        rec2 = logging.LogRecord("x", logging.ERROR, "f", 1, "failed", (), sys.exc_info())
    rf.filter(rec2)
    assert SECRET not in (rec2.exc_text or "") and rec2.exc_info is None


# ---------------------------------------------------------------- backoff
def test_backoff_schedule_and_jitter():
    b = Backoff(rand=lambda: 0.0)
    assert [b.next_delay() for _ in range(7)] == [2, 5, 10, 30, 60, 60, 60]
    b.reset()
    assert b.next_delay() == 2
    hi = Backoff(rand=lambda: 1.0)
    assert hi.next_delay() == pytest.approx(2.5)
    import random
    j = Backoff()
    for _ in range(50):
        d = j.next_delay()
        j.index = 0
        assert 2 <= d <= 2.5


# ---------------------------------------------------------------- supervisor (fakes)
class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Handle:
    def __init__(self, probes=(PROBE_OK,), alive=True, tcp=True):
        self.probes, self.alive, self.tcp, self.closed, self.n = list(probes), alive, tcp, False, 0

    def is_alive(self):
        return self.alive

    def probe_remote(self, timeout=0):
        r = self.probes[min(self.n, len(self.probes) - 1)]
        self.n += 1
        return r

    def tcp_check(self, timeout=0):
        return self.tcp

    def close(self):
        self.closed = True


def make_sup(connects, *, opts=None, cfgs=None, max_waits=60, port_free=lambda p: True, on_wait=None):
    cfg = build_config(settings())
    clock, waits = Clock(), []
    seq, cfg_seq = list(connects), list(cfgs or [])
    holder = {}

    def connect(c):
        item = seq.pop(0) if seq else TunnelConnectError("end")
        if isinstance(item, BaseException):
            raise item
        return item

    def load():
        return cfg_seq.pop(0) if len(cfg_seq) > 1 else (cfg_seq[0] if cfg_seq else cfg)

    def wait(sec):
        waits.append(sec)
        clock.t += sec
        if on_wait:
            on_wait(holder["sup"], len(waits))
        if len(waits) >= max_waits or (not seq and holder["sup"].state in (UP,) and len(waits) > 3 and False):
            holder["sup"].stop()
        return holder["sup"].stop_event.is_set()

    sup = TunnelSupervisor(load, connect, options=opts or SupervisorOptions(), backoff=Backoff(rand=lambda: 0.0),
                           clock=clock, wait=wait, port_free=port_free, tcp_ok=lambda p: True)
    holder["sup"] = sup
    return sup, waits, clock


def test_reconnect_after_drop_with_backoff_and_outage_logging(caplog):
    h1, h2 = Handle(probes=[PROBE_OK, PROBE_DEAD, PROBE_DEAD]), Handle()
    sup, waits, _ = make_sup([h1, TunnelConnectError("no route"), TunnelConnectError("no route"), h2],
                             on_wait=lambda s, n: s.stop() if s.total_connects == 2 and n > 12 else None)
    with caplog.at_level(logging.INFO, logger="fo_scanner.tunnel"):
        sup.run()
    assert h1.closed and sup.total_connects == 2
    # health waits (10s) then reconnect delays 2 (after drop), 5, 10 (failed connects)
    assert waits[:6] == [10, 10, 10, 2, 5, 10]
    text = caplog.text
    assert "Tunnel DOWN" in text and "restored after" in text and "attempt(s)" in text


def test_transport_inactive_drops_immediately():
    h1 = Handle(alive=False)
    sup, waits, _ = make_sup([h1, Handle()], on_wait=lambda s, n: s.stop() if s.total_connects == 2 else None)
    sup.run()
    assert h1.closed and sup.total_connects == 2 and h1.n == 0


def test_remote_refused_is_degraded_not_reconnect():
    h = Handle(probes=[PROBE_REMOTE_REFUSED, PROBE_REMOTE_REFUSED, PROBE_OK])
    states = []
    sup, _, _ = make_sup([h], on_wait=lambda s, n: (states.append(s.state), s.stop() if n >= 5 else None))
    sup.run()
    assert DEGRADED in states and sup.total_connects == 1 and h.n >= 3  # never reconnected
    assert states.count(DOWN) == 0


def test_tcp_check_failure_needs_two_strikes():
    h = Handle(tcp=False)
    sup, _, _ = make_sup([h, Handle()], on_wait=lambda s, n: s.stop() if s.total_connects == 2 else None)
    sup.run()
    assert h.closed and sup.total_connects == 2 and h.n == 2


def test_auth_failure_long_backoff_then_blocked_until_credential_changes(caplog):
    opts = SupervisorOptions(auth_backoff=300, max_auth_failures=2, auth_blocked_poll=30)
    sup, waits, _ = make_sup([TunnelAuthError("server rejected the credential")] * 2, opts=opts, max_waits=6)
    with caplog.at_level(logging.INFO, logger="fo_scanner.tunnel"):
        sup.run()
    assert waits[0] == 300                      # long, not 2s
    assert sup.state in (AUTH_BLOCKED, "STOPPED") and waits[1:] == [30.0] * 5   # blocked: polling only
    assert len([w for w in waits if w == 300]) == 1   # no further login attempts
    assert "AUTHENTICATION FAILED" in caplog.text and "credential looks wrong" in caplog.text


def test_blocked_state_resumes_when_credential_changes():
    old = build_config(settings())
    new = build_config(settings(SSL_TUNNELING_DB="another-fake-pw-777"))
    handle = Handle()
    opts = SupervisorOptions(max_auth_failures=1, auth_blocked_poll=30)
    sup, waits, _ = make_sup([TunnelAuthError("x"), handle], opts=opts, cfgs=[old, old, old, new],
                             on_wait=lambda s, n: s.stop() if s.total_connects == 1 else None)
    sup.run()
    assert sup.total_connects == 1 and handle.n >= 0


def test_port_in_use_does_not_crash_loop(caplog):
    calls = {"connect": 0}
    sup, waits, _ = make_sup([Handle()], port_free=lambda p: False, max_waits=5)
    with caplog.at_level(logging.INFO, logger="fo_scanner.tunnel"):
        sup.run()
    assert sup.total_connects == 0 and waits == [15.0] * 5
    assert caplog.text.count("already in use") == 1       # logged once, not every poll
    assert "manual `ssh -L` tunnel" in caplog.text


def test_port_busy_then_takes_over_when_free():
    state = {"free": False}
    h = Handle()
    sup, waits, _ = make_sup([h], port_free=lambda p: state["free"],
                             on_wait=lambda s, n: (state.update(free=True) if n == 2 else None, s.stop() if s.total_connects else None))
    sup.run()
    assert sup.total_connects == 1


@pytest.mark.parametrize("exc,code", [(UnknownHostKeyError("k"), 3), (HostKeyChangedError("k"), 4)])
def test_host_key_problems_are_fatal_no_retry(exc, code):
    sup, waits, _ = make_sup([exc, Handle()])
    assert sup.run() == code and sup.total_connects == 0 and waits == []


def test_missing_config_is_fatal():
    sup, _, _ = make_sup([])
    sup.load_config = lambda: (_ for _ in ()).throw(TunnelConfigError("SSL_TUNNELING_DB is not set"))
    assert sup.run() == 2


def test_unexpected_exception_text_not_logged_and_loop_survives(caplog):
    sup, waits, _ = make_sup([RuntimeError(f"password was {SECRET}"), Handle()],
                             on_wait=lambda s, n: s.stop() if s.total_connects else None)
    with caplog.at_level(logging.DEBUG, logger="fo_scanner.tunnel"):
        sup.run()
    assert sup.total_connects == 1 and SECRET not in caplog.text and "unexpected RuntimeError" in caplog.text


def test_backoff_resets_only_after_stable_uptime():
    # unstable: drops after 10s → delay index keeps growing; stable (>=60s) → reset to 2
    h1 = Handle(alive=False)
    sup, waits, _ = make_sup([h1, Handle(alive=False), Handle()], opts=SupervisorOptions(stable_after=60, health_interval=10),
                             on_wait=lambda s, n: s.stop() if s.total_connects == 3 else None)
    sup.run()
    assert waits[:4] == [10, 2, 10, 5]  # drop after 10s uptime → backoff keeps growing (2 then 5)


def test_status_file_has_no_secret_and_tracks_state(tmp_path):
    from fo_scanner.tunnel.status import StatusFile
    path = tmp_path / "s" / "tunnel_status.json"
    sup, _, _ = make_sup([Handle()], on_wait=lambda s, n: s.stop())
    sup.status = StatusFile(path)
    sup.run()
    import json
    doc = json.loads(path.read_text())
    assert doc["state"] == "STOPPED" and doc["total_connects"] == 1 and SECRET not in path.read_text()
    assert doc["target"]["forward"].startswith("127.0.0.1:")


def test_secret_not_in_any_log_across_failure_modes(caplog):
    seq = [TunnelAuthError("server rejected the credential"), TunnelConnectError("down"), RuntimeError(SECRET), Handle(alive=False), Handle()]
    sup, _, _ = make_sup(seq, opts=SupervisorOptions(max_auth_failures=0, auth_backoff=1),
                         on_wait=lambda s, n: s.stop() if s.total_connects == 2 else None)
    with caplog.at_level(logging.DEBUG):
        sup.run()
    assert SECRET not in caplog.text and SECRET not in repr(sup.__dict__)


def test_loopback_only():
    assert TunnelConfig.LOCAL_BIND == "127.0.0.1"
