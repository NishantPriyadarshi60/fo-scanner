"""known_hosts handling (OpenSSH file, e.g. C:\\Users\\<you>\\.ssh\\known_hosts).

Unknown key  -> UnknownHostKeyError unless trust_new (then the key is *appended*; file not rewritten).
Changed key  -> HostKeyChangedError always.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from pathlib import Path

import paramiko

from fo_scanner.tunnel.errors import HostKeyChangedError, TunnelConfigError, UnknownHostKeyError

log = logging.getLogger("fo_scanner.tunnel")


def default_known_hosts() -> Path:
    return Path.home() / ".ssh" / "known_hosts"


def host_label(host: str, port: int) -> str:
    return host if port == 22 else f"[{host}]:{port}"


def load_known(path: Path) -> paramiko.HostKeys:
    hk = paramiko.HostKeys()
    if path.exists():
        try:
            hk.load(str(path))
        except OSError as exc:
            raise TunnelConfigError(f"cannot read known_hosts ({type(exc).__name__})") from None
    return hk


def known_key_types(path: Path, host: str, port: int) -> list[str]:
    """Key algorithms we already trust for this host (so negotiation picks one we can verify)."""
    entry = load_known(path).lookup(host_label(host, port))
    if not entry:
        return []
    names: list[str] = []
    for kt in entry.keys():
        if kt == "ssh-rsa":
            names += ["rsa-sha2-512", "rsa-sha2-256", "ssh-rsa"]
        else:
            names.append(kt)
    return names


def append_known_host(path: Path, host: str, port: int, key: paramiko.PKey) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    prefix = ""
    if path.exists() and path.stat().st_size:
        with path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) not in (b"\n",):
                prefix = "\n"
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(f"{prefix}{host_label(host, port)} {key.get_name()} {key.get_base64()}\n")


def verify_host_key(path: Path, host: str, port: int, key: paramiko.PKey, *, trust_new: bool) -> str:
    """Return 'known' or 'added'; raise on unknown/changed."""
    label = host_label(host, port)
    entry = load_known(path).lookup(label)
    fp = _fingerprint(key)
    if entry is None:
        if not trust_new:
            raise UnknownHostKeyError(
                f"host key for {label} not in known_hosts ({path}); server offers {key.get_name()} {fp}. "
                "Connect once with `ssh` to accept it, or run with --trust-new-host"
            )
        append_known_host(path, host, port, key)
        log.warning("Recorded NEW host key for %s (%s %s) in %s", label, key.get_name(), fp, path)
        return "added"
    stored = entry.get(key.get_name())
    if stored is None or stored.asbytes() != key.asbytes():
        raise HostKeyChangedError(
            f"HOST KEY FOR {label} HAS CHANGED (server now offers {key.get_name()} {fp}). "
            "Not connecting: possible man-in-the-middle, or the server was rebuilt. "
            f"If you are sure, remove the old line from {path} (ssh-keygen -R) and reconnect."
        )
    return "known"


def _fingerprint(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")
