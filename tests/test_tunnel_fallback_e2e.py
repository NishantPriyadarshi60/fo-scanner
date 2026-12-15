"""Recorder + tunnel + throwaway Postgres: tunnel drops → snapshot queued locally → tunnel back → replayed.

Skipped automatically when Postgres server binaries are not available.
"""

import dataclasses
import logging
import os
import shutil
import subprocess
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from fo_scanner import db as dbmod
from fo_scanner.config import Settings
from fo_scanner.providers.dhan_adapter import NIFTY
from fo_scanner.recorder.chain_recorder import ChainRecorder, ChainTarget
from fo_scanner.recorder.fallback import LocalFallback
from fo_scanner.tunnel.backoff import Backoff
from fo_scanner.tunnel.credentials import TunnelConfig
from fo_scanner.tunnel.ssh_tunnel import ParamikoTunnel
from fo_scanner.tunnel.supervisor import SupervisorOptions, TunnelSupervisor
from ssh_test_server import FakeSSHServer, free_port
from test_fallback import _snap


def _pg_bin() -> Path | None:
    for cand in (os.environ.get("PG_BIN"), "/usr/lib/postgresql/17/bin", "/usr/lib/postgresql/16/bin",
                 "/usr/lib/postgresql/15/bin", "/usr/lib/postgresql/14/bin"):
        if cand and (Path(cand) / "initdb").exists():
            return Path(cand)
    found = shutil.which("initdb")
    return Path(found).parent if found else None


pytestmark = pytest.mark.skipif(_pg_bin() is None or os.name == "nt", reason="postgres server binaries not available")


def wait_for(pred, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


class FakeAdapter:
    def __init__(self):
        self.n = 0

    def option_chain(self, underlying, expiry):
        self.n += 1
        base = _snap()
        return dataclasses.replace(base, underlying=underlying, expiry=expiry,
                                   received_at=base.received_at + timedelta(minutes=self.n))


@pytest.fixture
def pg(tmp_path):
    binp = _pg_bin()
    data = tmp_path / "pgdata"
    subprocess.run([str(binp / "initdb"), "-D", str(data), "-U", "fo", "--auth=trust", "-E", "UTF8"],
                   check=True, capture_output=True)
    port = free_port()
    subprocess.run([str(binp / "pg_ctl"), "-D", str(data), "-o", f"-p {port} -c listen_addresses=127.0.0.1 -k {tmp_path}",
                    "-l", str(tmp_path / "pg.log"), "-w", "start"], check=True, capture_output=True)
    try:
        subprocess.run([str(binp / "createdb"), "-h", "127.0.0.1", "-p", str(port), "-U", "fo", "fo"],
                       check=True, capture_output=True)
        yield port
    finally:
        dbmod.reset_engine()
        subprocess.run([str(binp / "pg_ctl"), "-D", str(data), "-m", "immediate", "stop"], capture_output=True)


def test_snapshots_queue_while_tunnel_down_and_replay_when_it_returns(pg, tmp_path, caplog):
    srv = FakeSSHServer(password="fake-e2e-pw", backend_port=pg)
    kh = tmp_path / "known_hosts"
    kh.write_text(srv.known_hosts_line())
    local = free_port()
    cfg = TunnelConfig("127.0.0.1", srv.port, "tester", local, "127.0.0.1", pg, SecretStr("fake-e2e-pw"))
    sup = TunnelSupervisor(lambda: cfg, lambda c: ParamikoTunnel.connect(c, known_hosts=kh, keepalive=1),
                           options=SupervisorOptions(health_interval=0.1, probe_timeout=2),
                           backoff=Backoff(schedule=(0.2, 0.5), jitter=0.0))
    th = threading.Thread(target=sup.run, daemon=True)
    th.start()
    try:
        assert sup.wait_until_up(15)
        # the recorder talks to the *tunnel* port, exactly like DB_HOST=127.0.0.1 DB_PORT=15432 in production
        settings = Settings(_env_file=None, DHAN_CLIENT_ID="x", DHAN_ACCESS_TOKEN="x", DB_HOST="127.0.0.1",
                            DB_PORT=local, DB_NAME="fo", DB_USER="fo", DB_PASSWORD="x")
        dbmod.reset_engine()
        dbmod.ensure_schema(settings)
        rec = ChainRecorder(settings, adapter=FakeAdapter())
        rec.fallback = LocalFallback(fallback_dir=tmp_path / "fb", log_path=tmp_path / "fb.log")
        target = [ChainTarget(NIFTY, date.today() + timedelta(days=14))]

        def count():
            with dbmod.connect(settings) as conn:
                return conn.exec_driver_sql(f"select count(*) from {settings.db_schema}.chain_snapshots").scalar()

        assert len(rec.capture_once(target)) == 1 and count() == 1           # healthy path

        srv.accepting = False                                                   # SSH host unreachable
        srv.kill_connections()
        assert wait_for(lambda: sup.state != "UP")
        assert wait_for(lambda: not _tcp_open(local))                          # forwarded port is gone
        with caplog.at_level(logging.INFO):
            assert rec.capture_once(target) == []                              # DB unreachable → queued locally
        assert rec.fallback.pending_count() == 1
        assert "kept NIFTY" in caplog.text or "local Excel fallback" in caplog.text

        srv.accepting = True                                                    # tunnel supervisor reconnects by itself
        assert wait_for(lambda: sup.state == "UP" and sup.total_connects >= 2)
        ids = rec.capture_once(target)                                         # flushes backlog first, then stores new
        assert len(ids) == 1
        assert rec.fallback.pending_count() == 0
        assert count() == 3                                                    # 1 + replayed 1 + new 1
    finally:
        sup.stop()
        th.join(10)
        srv.close()


def _tcp_open(port):
    import socket
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return True
    except OSError:
        return False
