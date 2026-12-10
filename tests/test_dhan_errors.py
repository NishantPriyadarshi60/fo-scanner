import pytest

from fo_scanner.providers.dhan_adapter import (
    DhanAdapter,
    DhanAuthError,
    DhanRateLimitError,
)


def test_rl001_raises_rate_limit():
    with pytest.raises(DhanRateLimitError):
        DhanAdapter._unwrap_payload(
            {"status": "failure", "remarks": "RL001 Too many requests"}
        )


def test_auth_failure_raises():
    with pytest.raises(DhanAuthError):
        DhanAdapter._unwrap_payload(
            {"status": "failure", "remarks": "Invalid Token"}
        )
