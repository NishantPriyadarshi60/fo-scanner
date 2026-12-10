import base64
import json
from datetime import datetime, timedelta, timezone

from fo_scanner.auth_token import inspect_access_token, warn_if_token_expiring


def _jwt(payload: dict) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{header}.{body}.sig"


def test_inspect_reads_exp():
    exp = datetime.now(timezone.utc) + timedelta(hours=5)
    info = inspect_access_token(_jwt({"exp": int(exp.timestamp())}))
    assert info.parse_ok is True
    assert info.seconds_remaining is not None
    assert 4.9 * 3600 < info.seconds_remaining < 5.1 * 3600


def test_warn_expired(caplog):
    exp = datetime.now(timezone.utc) - timedelta(minutes=1)
    with caplog.at_level("ERROR"):
        warn_if_token_expiring(_jwt({"exp": int(exp.timestamp())}))
    assert any("EXPIRED" in r.message for r in caplog.records)
