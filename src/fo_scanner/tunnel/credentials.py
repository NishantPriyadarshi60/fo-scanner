"""Parse SSL_TUNNELING_DB (SSH tunnel credential) without ever exposing it.

Accepted formats (auto-detected, or forced with TUNNEL_CREDENTIAL_FORMAT):
  (a) just the password           -> host/user/port come from TUNNEL_* settings
  (b) user:password@host[:port]   -> optional ``ssh://`` prefix; the URI wins over TUNNEL_SSH_*
The password is kept in a pydantic ``SecretStr``; repr/str/errors never contain it.
In form (b) the password is taken literally (no %-decoding) up to the *last* ``@``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from fo_scanner.config import ROOT
from fo_scanner.tunnel.errors import TunnelConfigError

DEFAULT_HOST = "189.72.181.90"
DEFAULT_USER = "seleric_admin"

_URI_RE = re.compile(
    r"^(?:ssh://)?(?P<user>[^:@/\s]+):(?P<pw>.+)@"
    r"(?P<host>[A-Za-z0-9][A-Za-z0-9._-]*|\[[0-9A-Fa-f:]+\])(?::(?P<port>\d{1,5}))?$",
    re.DOTALL,
)

# Process-local key so fingerprints are useless outside this process.
_FP_KEY = os.urandom(16)


class TunnelSettings(BaseSettings):
    """Tunnel settings. Same loader as `fo_scanner.config.Settings` (pydantic-settings + project .env),
    but independent so the tunnel runs without Dhan credentials. Unknown .env keys are ignored."""

    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    ssl_tunneling_db: SecretStr | None = Field(default=None, alias="SSL_TUNNELING_DB")
    tunnel_credential_format: Literal["auto", "password", "uri"] = Field(
        default="auto", alias="TUNNEL_CREDENTIAL_FORMAT"
    )
    tunnel_ssh_host: str = Field(default=DEFAULT_HOST, alias="TUNNEL_SSH_HOST")
    tunnel_ssh_user: str = Field(default=DEFAULT_USER, alias="TUNNEL_SSH_USER")
    tunnel_ssh_port: int = Field(default=22, alias="TUNNEL_SSH_PORT", ge=1, le=65535)
    tunnel_local_port: int = Field(default=15432, alias="TUNNEL_LOCAL_PORT", ge=0, le=65535)
    tunnel_remote_host: str = Field(default="127.0.0.1", alias="TUNNEL_REMOTE_HOST")
    tunnel_remote_port: int = Field(default=5432, alias="TUNNEL_REMOTE_PORT", ge=1, le=65535)
    # Only used to warn when the recorder's DB_PORT differs from the tunnel's local port.
    db_port: int | None = Field(default=None, alias="DB_PORT")


@dataclass(frozen=True)
class TunnelConfig:
    ssh_host: str
    ssh_port: int
    ssh_user: str
    local_port: int
    remote_host: str
    remote_port: int
    password: SecretStr = field(repr=False)
    credential_format: str = "password"  # which form was detected (not secret)

    LOCAL_BIND = "127.0.0.1"  # forwarding is loopback-only; deliberately not configurable

    def fingerprint(self) -> str:
        """Short keyed hash to notice that the credential changed (in-memory only, never logged)."""
        return hmac.new(
            _FP_KEY, self.password.get_secret_value().encode("utf-8"), hashlib.sha256
        ).hexdigest()[:12]

    def describe(self) -> dict:
        """Non-secret summary, safe to print/log."""
        return {
            "ssh": f"{self.ssh_user}@{self.ssh_host}:{self.ssh_port}",
            "forward": f"{self.LOCAL_BIND}:{self.local_port} -> {self.remote_host}:{self.remote_port}",
            "credential_format": self.credential_format,
            "credential_set": bool(self.password.get_secret_value()),
        }

    def __repr__(self) -> str:  # explicit: never include the password
        return f"TunnelConfig({self.describe()})"

    __str__ = __repr__


def parse_credential(raw: str, mode: str = "auto") -> tuple[str | None, str, str | None, int | None, str]:
    """Return (user, password, host, port, detected_format). Raises TunnelConfigError (no value in text)."""
    value = raw.rstrip("\r\n")
    if not value:
        raise TunnelConfigError("SSL_TUNNELING_DB is empty")
    if mode == "password":
        return None, value, None, None, "password"
    m = _URI_RE.match(value)
    if m is None:
        if mode == "uri":
            raise TunnelConfigError(
                "SSL_TUNNELING_DB is not in user:password@host[:port] form (TUNNEL_CREDENTIAL_FORMAT=uri)"
            )
        return None, value, None, None, "password"
    port = int(m.group("port")) if m.group("port") else None
    if port is not None and not 1 <= port <= 65535:
        raise TunnelConfigError("SSL_TUNNELING_DB has an invalid SSH port")
    host = m.group("host").strip("[]")
    return m.group("user"), m.group("pw"), host, port, "uri"


def build_config(settings: TunnelSettings | None = None) -> TunnelConfig:
    s = settings or TunnelSettings()  # type: ignore[call-arg]
    if s.ssl_tunneling_db is None:
        raise TunnelConfigError("SSL_TUNNELING_DB is not set in the environment/.env")
    user, password, host, port, fmt = parse_credential(
        s.ssl_tunneling_db.get_secret_value(), s.tunnel_credential_format
    )
    cfg = TunnelConfig(
        ssh_host=host or s.tunnel_ssh_host,
        ssh_port=port or s.tunnel_ssh_port,
        ssh_user=user or s.tunnel_ssh_user,
        local_port=s.tunnel_local_port,
        remote_host=s.tunnel_remote_host,
        remote_port=s.tunnel_remote_port,
        password=SecretStr(password),
        credential_format=fmt,
    )
    if not cfg.ssh_host or not cfg.ssh_user:
        raise TunnelConfigError("SSH host/user must not be empty")
    return cfg
