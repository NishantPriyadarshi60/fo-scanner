from types import SimpleNamespace

import pytest

from fo_scanner.providers.readonly_client import (
    ReadOnlyBrokerError,
    ReadOnlyDhanClient,
)


def test_allows_option_chain():
    inner = SimpleNamespace(option_chain=lambda **kw: {"ok": True})
    client = ReadOnlyDhanClient(inner)
    assert client.option_chain(under_security_id=13) == {"ok": True}


def test_allows_expired_options_data():
    inner = SimpleNamespace(expired_options_data=lambda **kw: {"ok": True})
    client = ReadOnlyDhanClient(inner)
    assert client.expired_options_data(exchange_segment="NSE_FNO") == {"ok": True}


def test_blocks_typo_expire_options_data():
    inner = SimpleNamespace(expire_options_data=lambda **kw: {"bad": True})
    client = ReadOnlyDhanClient(inner)
    with pytest.raises(ReadOnlyBrokerError, match="expire_options_data"):
        client.expire_options_data()


def test_blocks_place_order():
    inner = SimpleNamespace(place_order=lambda **kw: "SHOULD_NOT_RUN")
    client = ReadOnlyDhanClient(inner)
    with pytest.raises(ReadOnlyBrokerError, match="place_order"):
        client.place_order(security_id="1333", quantity=1)


def test_blocks_get_fund_limits():
    inner = SimpleNamespace(get_fund_limits=lambda: {})
    client = ReadOnlyDhanClient(inner)
    with pytest.raises(ReadOnlyBrokerError):
        client.get_fund_limits()


def test_adapter_has_no_public_raw_client():
    from fo_scanner.providers.dhan_adapter import DhanAdapter

    assert not hasattr(DhanAdapter, "_client")
    # Instance attribute should be name-mangled, not a public SDK handle.
    # We only check the class does not document a public client API.
    public = [n for n in dir(DhanAdapter) if "client" in n.lower()]
    assert public == []
