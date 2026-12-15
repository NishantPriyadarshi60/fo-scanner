import inspect

import pytest
from dhanhq import dhanhq

from fo_scanner.providers.readonly_client import (
    ALLOWED_DHAN_METHODS,
    BLOCKED_EXAMPLES,
    ReadOnlyBrokerError,
    ReadOnlyDhanClient,
)

SDK_METHODS = {n for n, _ in inspect.getmembers(dhanhq, callable) if not n.startswith("_")}
DATA_ONLY = {"expiry_list", "option_chain", "ticker_data", "ohlc_data", "quote_data",
             "historical_daily_data", "intraday_minute_data", "expired_options_data"}


class Fake:
    def __getattr__(self, name):
        return lambda **kw: {"called": name, "kw": kw}


def test_allowlist_names_exist_in_installed_sdk():
    assert ALLOWED_DHAN_METHODS <= SDK_METHODS, ALLOWED_DHAN_METHODS - SDK_METHODS


def test_allowlist_is_exactly_the_data_surface():
    assert set(ALLOWED_DHAN_METHODS) == DATA_ONLY


@pytest.mark.parametrize("name", sorted(SDK_METHODS - DATA_ONLY))
def test_every_other_sdk_method_is_blocked(name):
    client = ReadOnlyDhanClient(Fake())
    with pytest.raises(ReadOnlyBrokerError):
        getattr(client, name)


@pytest.mark.parametrize("name", BLOCKED_EXAMPLES)
def test_order_and_account_examples_blocked(name):
    with pytest.raises(ReadOnlyBrokerError):
        getattr(ReadOnlyDhanClient(Fake()), name)


def test_history_methods_reachable_and_http_internals_hidden():
    c = ReadOnlyDhanClient(Fake())
    assert c.intraday_minute_data(security_id="1")["called"] == "intraday_minute_data"
    assert c.expired_options_data(strike="ATM")["called"] == "expired_options_data"
    for name in ("dhan_http", "dhan_context", "_send_request", "post"):
        with pytest.raises((ReadOnlyBrokerError, AttributeError)):
            getattr(c, name)
    with pytest.raises(ReadOnlyBrokerError):
        c.place_order = lambda: None
