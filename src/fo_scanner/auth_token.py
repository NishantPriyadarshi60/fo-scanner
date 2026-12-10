"""Non-secret helpers for Dhan JWT access-token lifetime warnings."""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TokenLifetime:
    expires_at: datetime | None
    seconds_remaining: float | None
    parse_ok: bool


def _b64url_json(segment: str) -> dict:
    pad = "=" * (-len(segment) % 4)
    raw = base64.urlsafe_b64decode(segment + pad)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JWT payload is not an object")
    return data


def inspect_access_token(token: str) -> TokenLifetime:
    """Read JWT `exp` without verifying the signature (alert-only)."""
    token = (token or "").strip()
    parts = token.split(".")
    if len(parts) < 2:
        return TokenLifetime(expires_at=None, seconds_remaining=None, parse_ok=False)
    try:
        payload = _b64url_json(parts[1])
        exp = payload.get("exp")
        if exp is None:
            return TokenLifetime(expires_at=None, seconds_remaining=None, parse_ok=True)
        expires_at = datetime.fromtimestamp(float(exp), tz=timezone.utc)
        remaining = (expires_at - datetime.now(timezone.utc)).total_seconds()
        return TokenLifetime(
            expires_at=expires_at, seconds_remaining=remaining, parse_ok=True
        )
    except Exception:
        return TokenLifetime(expires_at=None, seconds_remaining=None, parse_ok=False)


def warn_if_token_expiring(token: str, *, warn_within_sec: float = 7200.0) -> TokenLifetime:
    """Log a warning when the access token is missing, unreadable, or near expiry."""
    info = inspect_access_token(token)
    if not info.parse_ok:
        log.warning(
            "Dhan access token is not a readable JWT — cannot warn on expiry; "
            "renew per docs/TOKEN_RENEWAL.md if API calls start failing"
        )
        return info
    if info.seconds_remaining is None:
        log.warning("Dhan access token JWT has no exp claim")
        return info
    if info.seconds_remaining <= 0:
        log.error(
            "Dhan access token EXPIRED at %s UTC — renew .env and restart recorder",
            info.expires_at,
        )
    elif info.seconds_remaining <= warn_within_sec:
        hours = info.seconds_remaining / 3600.0
        log.warning(
            "Dhan access token expires in %.1fh (%s UTC) — renew before session ends",
            hours,
            info.expires_at,
        )
    return info
