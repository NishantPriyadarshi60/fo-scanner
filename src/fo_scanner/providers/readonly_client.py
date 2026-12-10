"""Block trading / funds / account methods on the broker SDK client."""

from __future__ import annotations

from typing import Any, Final

# Data-only surface for this product. Expand deliberately when a read API is needed.
ALLOWED_DHAN_METHODS: Final[frozenset[str]] = frozenset(
    {
        "expiry_list",
        "option_chain",
        "ticker_data",
        "ohlc_data",
        "quote_data",
        "historical_daily_data",
        "intraday_minute_data",
        "intraday_minute_data_grouped",
        "expired_options_data",  # DhanHQ history; allowlist must match SDK name
    }
)

# Common trading / account entry points that must never be callable via the adapter.
BLOCKED_EXAMPLES: Final[tuple[str, ...]] = (
    "place_order",
    "modify_order",
    "cancel_order",
    "place_slice_order",
    "get_order_list",
    "get_positions",
    "get_holdings",
    "get_fund_limits",
    "get_trade_book",
    "get_order_by_id",
)


class ReadOnlyBrokerError(PermissionError):
    """Raised when code attempts a non-data broker method."""


class ReadOnlyDhanClient:
    """Proxy: only allowlisted read methods are reachable."""

    def __init__(self, client: Any) -> None:
        object.__setattr__(self, "_ReadOnlyDhanClient__inner", client)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in ALLOWED_DHAN_METHODS:
            raise ReadOnlyBrokerError(
                f"Blocked broker method {name!r}. "
                "This app exposes data APIs only (no orders/funds/account)."
            )
        inner = object.__getattribute__(self, "_ReadOnlyDhanClient__inner")
        return getattr(inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise ReadOnlyBrokerError("ReadOnlyDhanClient is immutable")
