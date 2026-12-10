import pytest

from fo_scanner.providers.dhan_adapter import (
    DhanAdapter,
    DhanAuthError,
    DhanRateLimitError,
)


def _chain(oc_extra: dict | None = None) -> dict:
    node = {
        "ce": {"oi": 12380745, "last_price": 120.0},
        "pe": {"oi": 807, "last_price": 80.0},
    }
    if oc_extra:
        node.update(oc_extra)
    return {
        "status": "success",
        "remarks": "",
        "data": {"last_price": 25807.5, "oc": {"25800.000000": node}},
    }


def test_success_chain_with_807_in_numbers_parses():
    payload = DhanAdapter._unwrap_payload(_chain())
    assert payload["last_price"] == 25807.5


def test_success_nested_envelope_with_807_parses():
    resp = {
        "status": "success",
        "data": {"status": "success", "data": {"last_price": 25807.5, "oc": {}}},
    }
    assert DhanAdapter._unwrap_payload(resp)["last_price"] == 25807.5


@pytest.mark.parametrize("text", ["RL001", "UNAUTHORIZED", "Invalid Token", "807"])
def test_success_payload_with_error_words_in_data_does_not_raise(text):
    resp = _chain()
    resp["data"]["note"] = text
    resp["data"]["oc"]["25800.000000"]["ce"]["remarks"] = text
    assert DhanAdapter._unwrap_payload(resp)["last_price"] == 25807.5


@pytest.mark.parametrize("code", ["DH-901", "807"])
def test_failure_with_error_code_raises_auth(code):
    with pytest.raises(DhanAuthError):
        DhanAdapter._unwrap_payload(
            {
                "status": "failure",
                "remarks": {"error_code": code, "error_type": "x", "error_message": "y"},
                "data": "",
            }
        )


def test_failure_with_invalid_token_remarks_raises_auth():
    with pytest.raises(DhanAuthError):
        DhanAdapter._unwrap_payload(
            {"status": "failure", "remarks": "Invalid Token", "data": ""}
        )


def test_failure_top_level_error_fields_raise_auth():
    with pytest.raises(DhanAuthError):
        DhanAdapter._unwrap_payload(
            {"status": "failure", "errorCode": "DH-901", "errorMessage": "bad"}
        )


def test_rl001_failure_raises_rate_limit():
    with pytest.raises(DhanRateLimitError):
        DhanAdapter._unwrap_payload(
            {"status": "failure", "remarks": "RL001 Too many requests"}
        )


def test_rl001_sdk_remarks_dict_raises_rate_limit():
    with pytest.raises(DhanRateLimitError):
        DhanAdapter._unwrap_payload(
            {
                "status": "failure",
                "remarks": {
                    "error_code": "RL001",
                    "error_type": "RATE_LIMIT_ERROR",
                    "error_message": "Too many requests.",
                },
                "data": "",
            }
        )


def test_nested_envelope_failure_with_auth_code_raises_auth():
    with pytest.raises(DhanAuthError):
        DhanAdapter._unwrap_payload(
            {
                "status": "success",
                "data": {"status": "failure", "data": "", "remarks": "Token Expired"},
            }
        )


def test_generic_failure_still_runtime_error():
    with pytest.raises(RuntimeError) as exc:
        DhanAdapter._unwrap_payload(
            {"status": "failure", "remarks": "Something else", "data": ""}
        )
    assert not isinstance(exc.value, (DhanAuthError, DhanRateLimitError))
