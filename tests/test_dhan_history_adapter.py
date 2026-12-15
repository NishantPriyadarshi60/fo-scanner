from datetime import date

import pytest

from fo_scanner.providers import dhan_adapter as da
from fo_scanner.providers.dhan_adapter import DhanAdapter, DhanAuthError, DhanRateLimitError, NIFTY
from fo_scanner.providers.readonly_client import ReadOnlyDhanClient


class FakeSDK:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def intraday_minute_data(self, **kw):
        self.calls.append(("intraday_minute_data", kw))
        return self.resp

    def expired_options_data(self, **kw):
        self.calls.append(("expired_options_data", kw))
        return self.resp

    def place_order(self, **kw):  # pragma: no cover - must be unreachable
        raise AssertionError("order reached")


def make(resp):
    a = DhanAdapter.__new__(DhanAdapter)
    sdk = FakeSDK(resp)
    a._DhanAdapter__client = ReadOnlyDhanClient(sdk)
    a.limiter = da.RateLimiter(0)
    a.history_limiter = da.RateLimiter(0)
    return a, sdk


OK_INTRADAY = {"status": "success", "remarks": "", "data": {
    "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [5],
    "timestamp": [1796440500], "open_interest": [100]}}
OK_ROLL = {"status": "success", "remarks": "", "data": {"data": {"ce": {
    "close": [10.0], "oi": [5], "strike": [26000.0], "spot": [25990.0], "timestamp": [1796440500]}, "pe": None}}}


def test_futures_call_uses_documented_sdk_params():
    a, sdk = make(OK_INTRADAY)
    pr, raw = a.futures_intraday_minutes(52175, date(2026, 12, 7), date(2026, 12, 11))
    name, kw = sdk.calls[0]
    assert name == "intraday_minute_data"
    assert kw == {"security_id": "52175", "exchange_segment": "NSE_FNO", "instrument_type": "FUTIDX",
                  "from_date": "2026-12-07", "to_date": "2026-12-11", "interval": 1, "oi": True}
    assert pr.bars[0].oi == 100 and raw is OK_INTRADAY


def test_expired_options_call_params():
    a, sdk = make(OK_ROLL)
    pr, _ = a.expired_options(NIFTY, date(2026, 11, 3), date(2026, 11, 3), strike="atm+2", option_type="put")
    _, kw = sdk.calls[0]
    assert kw["security_id"] == "13" and kw["exchange_segment"] == "NSE_FNO" and kw["instrument_type"] == "OPTIDX"
    assert kw["strike"] == "ATM+2" and kw["drv_option_type"] == "PUT" and kw["expiry_flag"] == "WEEK"
    assert kw["expiry_code"] == 1 and kw["interval"] == 1
    assert set(kw["required_data"]) == {"open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"}
    assert pr.bars[0].label == "ATM+2" and pr.bars[0].strike == 26000.0


@pytest.mark.parametrize("kw", [
    {"strike": "ATM+11"}, {"strike": "OTM1"}, {"option_type": "BOTH"}, {"expiry_flag": "DAY"},
    {"expiry_code": 0}, {"interval": 2}, {"required_data": ("bid",)},
])
def test_expired_options_validation(kw):
    a, sdk = make(OK_ROLL)
    with pytest.raises(ValueError):
        a.expired_options(NIFTY, date(2026, 11, 3), date(2026, 11, 3), **kw)
    assert sdk.calls == []


def test_futures_span_and_order_validation():
    a, sdk = make(OK_INTRADAY)
    with pytest.raises(ValueError):
        a.futures_intraday_minutes(1, date(2026, 1, 1), date(2026, 6, 1))
    with pytest.raises(ValueError):
        a.futures_intraday_minutes(1, date(2026, 2, 1), date(2026, 1, 1))
    assert sdk.calls == []


@pytest.mark.parametrize("code,exc", [("DH-904", DhanRateLimitError), ("DH-901", DhanAuthError),
                                      ("RL001", DhanRateLimitError)])
def test_history_errors_classified(code, exc):
    a, _ = make({"status": "failure", "remarks": {"error_code": code, "error_type": "x", "error_message": "m"}, "data": ""})
    with pytest.raises(exc):
        a.expired_options(NIFTY, date(2026, 11, 3), date(2026, 11, 3))
    with pytest.raises(exc):
        a.futures_intraday_minutes(1, date(2026, 11, 3), date(2026, 11, 3))


def test_data_error_is_generic_failure():
    a, _ = make({"status": "failure", "remarks": {"error_code": "DH-907", "error_type": "Data_Error",
                                                    "error_message": "no data"}, "data": ""})
    with pytest.raises(RuntimeError) as ei:
        a.expired_options(NIFTY, date(2026, 11, 3), date(2026, 11, 3))
    assert not isinstance(ei.value, (DhanAuthError, DhanRateLimitError))
