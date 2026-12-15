"""Tunnel errors. Messages are fixed strings: they never contain the credential."""

from __future__ import annotations


class TunnelError(Exception):
    """Base class."""


class TunnelConfigError(TunnelError):
    """Missing/invalid configuration (never includes the secret value)."""


class TunnelConnectError(TunnelError):
    """Network-level failure (DNS, refused, timeout, banner, dropped)."""


class TunnelAuthError(TunnelError):
    """Server rejected the credential (or does not offer password auth)."""


class UnknownHostKeyError(TunnelError):
    """Server key is not in known_hosts and --trust-new-host was not given."""


class HostKeyChangedError(TunnelError):
    """Server key differs from the one in known_hosts — possible MITM; never auto-trusted."""


class PortInUseError(TunnelError):
    """Local forwarding port is already bound by another process."""
