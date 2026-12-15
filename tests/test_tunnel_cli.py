import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET = "Zq9-cli-FAKE-pw"


def run(env_extra, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SSL_TUNNELING", "TUNNEL_"))}
    # The project's real .env (if present on this machine) must not leak into these tests:
    # explicit env vars beat .env, so pin every tunnel setting (empty string = "not set").
    env.update({"SSL_TUNNELING_DB": "", "TUNNEL_SSH_HOST": "189.72.181.90", "TUNNEL_SSH_USER": "seleric_admin",
                "TUNNEL_SSH_PORT": "22", "TUNNEL_LOCAL_PORT": "15432", "TUNNEL_REMOTE_HOST": "127.0.0.1",
                "TUNNEL_REMOTE_PORT": "5432"})
    env.update(env_extra)
    env["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run([sys.executable, "-m", "fo_scanner.tunnel", *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def test_check_config_password_format_prints_no_secret():
    r = run({"SSL_TUNNELING_DB": SECRET}, "--check-config")
    assert r.returncode == 0 and "seleric_admin@189.72.181.90:22" in r.stdout
    assert "15432 -> 127.0.0.1:5432" in r.stdout and SECRET not in r.stdout + r.stderr


def test_check_config_uri_format():
    r = run({"SSL_TUNNELING_DB": f"bob:{SECRET}@10.1.2.3:2222"}, "--check-config")
    assert r.returncode == 0 and "bob@10.1.2.3:2222" in r.stdout and SECRET not in r.stdout + r.stderr


def test_missing_credential_exit_2_clear_message():
    r = run({}, "--check-config")
    assert r.returncode == 2 and ("is not set" in r.stderr or "is empty" in r.stderr)


def test_script_entrypoint_matches_module():
    env = {**os.environ, "SSL_TUNNELING_DB": SECRET, "TUNNEL_LOCAL_PORT": "15432", "TUNNEL_SSH_HOST": "189.72.181.90",
           "TUNNEL_SSH_USER": "seleric_admin", "TUNNEL_SSH_PORT": "22", "TUNNEL_REMOTE_HOST": "127.0.0.1",
           "TUNNEL_REMOTE_PORT": "5432"}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_tunnel.py"), "--check-config"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and SECRET not in r.stdout + r.stderr


def test_bad_port_in_credential_does_not_leak():
    r = run({"SSL_TUNNELING_DB": f"bob:{SECRET}@host:99999"}, "--check-config")
    assert r.returncode == 2 and SECRET not in r.stdout + r.stderr
