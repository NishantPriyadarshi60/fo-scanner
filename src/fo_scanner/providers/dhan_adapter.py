"""Dhan provider adapter → typed models. Analysis code must not parse raw Dhan dicts."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from dhanhq import DhanContext, dhanhq

from fo_scanner.config import Settings, get_settings
from fo_scanner.providers.dhan_history import (
    INTRADAY_MAX_DAYS,
    ROLLING_FIELDS,
    MinuteBar,
    ParseResult,
    parse_intraday_bars,
    parse_rolling_option,
    parse_strike_label,
    validate_interval,
)
from fo_scanner.providers.readonly_client import ReadOnlyDhanClient


@dataclass(frozen=True)
class UnderlyingSpec:
    key: str
    security_id: int
    exchange_segment: str
    # Lot / multiplier for max-pain units — verify on live account before trusting P&L scale.
    multiplier: float = 1.0


# Start with Nifty only in production recorder until stable; Bank Nifty listed for later.
NIFTY = UnderlyingSpec("NIFTY", 13, "IDX_I", multiplier=1.0)
BANKNIFTY = UnderlyingSpec("BANKNIFTY", 25, "IDX_I", multiplier=1.0)


@dataclass(frozen=True)
class ChainLeg:
    strike: float
    option_type: str  # CE | PE
    security_id: int | None
    last_price: float | None
    bid: float | None
    ask: float | None
    bid_qty: int | None
    ask_qty: int | None
    volume: int | None
    oi: int | None
    # Dhan sends previous_oi, not oi_change — we derive oi_change = oi - previous_oi.
    previous_oi: int | None
    oi_change: int | None
    previous_close_price: float | None
    average_price: float | None
    iv: float | None
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None


@dataclass(frozen=True)
class OptionChainSnapshot:
    underlying: UnderlyingSpec
    expiry: date
    underlying_ltp: float | None
    legs: tuple[ChainLeg, ...]
    raw: dict[str, Any]
    received_at: datetime
    # Provider often omits true OI publish time — leave None until verified.
    price_obs_at: datetime | None
    oi_obs_at: datetime | None
    greeks_obs_at: datetime | None
    # Set when a snapshot is queued locally, so replay can match the same row
    # even if two fetches share a clock tick.
    fallback_id: str | None = None


class DhanRateLimitError(RuntimeError):
    """Raised when Dhan reports RL001 / rate limiting."""


class DhanAuthError(RuntimeError):
    """Raised when Dhan rejects the access token."""


def _is_failure_status(value: Any) -> bool:
    return str(value or "").strip().lower() != "success"


def _collect_error_fields(node: Any, texts: list[str], codes: list[str]) -> None:
    """Collect structured error fields (and remarks dicts) — never the data payload."""
    if not isinstance(node, dict):
        return
    for key in ("remarks", "errorCode", "errorType", "errorMessage",
                "error_code", "error_type", "error_message"):
        value = node.get(key)
        if isinstance(value, dict):
            _collect_error_fields(value, texts, codes)
        elif value is not None and str(value).strip():
            texts.append(str(value))
            if key.lower() in ("errorcode", "error_code"):
                codes.append(str(value).strip().upper())


def _response_failed(resp: dict[str, Any]) -> bool:
    if _is_failure_status(resp.get("status")):
        return True
    data = resp.get("data")
    # Observed SDK shape: data == {"status": ..., "data": <payload>}
    return (
        isinstance(data, dict)
        and {"status", "data"} <= set(data.keys())
        and _is_failure_status(data.get("status"))
    )


def _raise_if_provider_error(resp: dict[str, Any]) -> None:
    """Classify rate-limit / auth failures from structured error fields only.

    Only failed responses are inspected (outer status != "success", or the
    nested {"status", "data"} envelope reporting a non-success status).
    """
    if not _response_failed(resp):
        return

    texts: list[str] = []
    codes: list[str] = []
    _collect_error_fields(resp, texts, codes)
    data = resp.get("data")
    if isinstance(data, dict):
        _collect_error_fields(data, texts, codes)

    combined = " ".join(texts).upper()
    detail = texts[0] if texts else ""
    tokens = set(re.findall(r"[A-Z0-9]+(?:-[A-Z0-9]+)*", combined)) | set(codes)
    if tokens & {"RL001", "DH-904"} or "RATE LIMIT" in combined:
        raise DhanRateLimitError(f"Dhan rate limited: {detail or 'RL001'}")
    if tokens & {"DH-901", "807"} or any(
        phrase in combined
        for phrase in ("INVALID TOKEN", "TOKEN EXPIRED", "UNAUTHORIZED")
    ):
        raise DhanAuthError(f"Dhan auth rejected: {detail or 'token'}")


class RateLimiter:
    """Enforce minimum spacing between unique option-chain requests."""

    def __init__(self, min_interval_sec: float) -> None:
        self.min_interval_sec = min_interval_sec
        self._last = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last = time.monotonic()


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_leg(strike: float, option_type: str, node: dict[str, Any] | None) -> ChainLeg | None:
    if not node:
        return None
    greeks = node.get("greeks") or {}
    oi = _int(node.get("oi"))
    previous_oi = _int(node.get("previous_oi"))
    # Dhan option-chain docs expose previous_oi, not oi_change.
    explicit_change = _int(node.get("oi_change"))
    if explicit_change is not None:
        oi_change = explicit_change
    elif oi is not None and previous_oi is not None:
        oi_change = oi - previous_oi
    else:
        oi_change = None
    return ChainLeg(
        strike=strike,
        option_type=option_type,
        security_id=_int(node.get("security_id")),
        last_price=_num(node.get("last_price")),
        bid=_num(node.get("top_bid_price")),
        ask=_num(node.get("top_ask_price")),
        bid_qty=_int(node.get("top_bid_quantity")),
        ask_qty=_int(node.get("top_ask_quantity")),
        volume=_int(node.get("volume")),
        oi=oi,
        previous_oi=previous_oi,
        oi_change=oi_change,
        previous_close_price=_num(node.get("previous_close_price")),
        average_price=_num(node.get("average_price")),
        iv=_num(node.get("implied_volatility")),
        delta=_num(greeks.get("delta")),
        gamma=_num(greeks.get("gamma")),
        theta=_num(greeks.get("theta")),
        vega=_num(greeks.get("vega")),
    )


class DhanAdapter:
    """Market-data adapter. Order/fund methods are blocked at the client proxy."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        token = self.settings.dhan_access_token.get_secret_value()
        ctx = DhanContext(self.settings.dhan_client_id, token)
        # Never expose the raw SDK client on this object.
        self.__client = ReadOnlyDhanClient(dhanhq(ctx))
        self.limiter = RateLimiter(self.settings.chain_min_interval_sec)
        # History (Data API: 5 req/s documented) — separate, conservative spacing so
        # probes never eat into the option-chain budget's timing.
        self.history_limiter = RateLimiter(1.0)

    @staticmethod
    def _unwrap_payload(resp: dict[str, Any]) -> Any:
        """Dhan SDK may nest as {status, data: {status, data: ...}}."""
        _raise_if_provider_error(resp)
        if resp.get("status") != "success":
            raise RuntimeError(f"Dhan request failed: {resp.get('remarks')}")
        data = resp.get("data")
        # Observed SDK shape: data == {"status": "success", "data": <payload>}
        if isinstance(data, dict) and set(data.keys()) >= {"status", "data"}:
            if data.get("status") != "success":
                raise RuntimeError(f"Dhan nested failure: {data.get('status')}")
            return data.get("data")
        return data

    def expiry_list(self, underlying: UnderlyingSpec) -> list[date]:
        self.limiter.wait()
        resp = self.__client.expiry_list(
            under_security_id=underlying.security_id,
            under_exchange_segment=underlying.exchange_segment,
        )
        payload = self._unwrap_payload(resp)
        items: list[Any]
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            items = payload.get("data") or payload.get("expiries") or []
        else:
            items = []
        out: list[date] = []
        for item in items:
            if isinstance(item, str):
                out.append(date.fromisoformat(item[:10]))
            elif isinstance(item, dict):
                raw = item.get("expiry") or item.get("expiry_date")
                if raw:
                    out.append(date.fromisoformat(str(raw)[:10]))
        return sorted(out)

    def option_chain(self, underlying: UnderlyingSpec, expiry: date) -> OptionChainSnapshot:
        self.limiter.wait()
        received_at = datetime.now(timezone.utc)
        resp = self.__client.option_chain(
            under_security_id=underlying.security_id,
            under_exchange_segment=underlying.exchange_segment,
            expiry=expiry.isoformat(),
        )
        data = self._unwrap_payload(resp)
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected option_chain payload type: {type(data).__name__}")
        oc = data.get("oc") or {}
        legs: list[ChainLeg] = []
        for strike_key, node in oc.items():
            strike = float(strike_key)
            ce = _parse_leg(strike, "CE", (node or {}).get("ce"))
            pe = _parse_leg(strike, "PE", (node or {}).get("pe"))
            if ce:
                legs.append(ce)
            if pe:
                legs.append(pe)
        legs.sort(key=lambda x: (x.strike, x.option_type))
        return OptionChainSnapshot(
            underlying=underlying,
            expiry=expiry,
            underlying_ltp=_num(data.get("last_price")),
            legs=tuple(legs),
            raw=resp,
            received_at=received_at,
            price_obs_at=None,
            oi_obs_at=None,
            greeks_obs_at=None,
        )

    # ---- read-only history (Stage A dev data) --------------------------------
    def futures_intraday_minutes(
        self,
        security_id: int | str,
        from_date: date,
        to_date: date,
        *,
        interval: int = 1,
        exchange_segment: str = "NSE_FNO",
        instrument: str = "FUTIDX",
        oi: bool = True,
    ) -> tuple[ParseResult, dict[str, Any]]:
        """1-min (or 5/15/25/60) candles + OI via `intraday_minute_data` (POST /charts/intraday).

        Docs: ≤90 days per call; only *active* contracts (pass the futures security id
        from the instrument master). Returns (parsed bars, raw response).
        """
        interval = validate_interval(interval)
        if to_date < from_date:
            raise ValueError("to_date must be on/after from_date")
        if (to_date - from_date).days > INTRADAY_MAX_DAYS:
            raise ValueError(f"intraday history allows at most {INTRADAY_MAX_DAYS} days per call")
        self.history_limiter.wait()
        resp = self.__client.intraday_minute_data(
            security_id=str(security_id),
            exchange_segment=exchange_segment,
            instrument_type=instrument,
            from_date=from_date.isoformat(),
            to_date=to_date.isoformat(),
            interval=interval,
            oi=oi,
        )
        return parse_intraday_bars(self._unwrap_payload(resp)), resp

    def expired_options(
        self,
        underlying: UnderlyingSpec,
        from_date: date,
        to_date: date,
        *,
        strike: str = "ATM",
        option_type: str = "CALL",
        expiry_flag: str = "WEEK",
        expiry_code: int = 1,
        interval: int = 1,
        required_data: tuple[str, ...] = ROLLING_FIELDS,
        exchange_segment: str = "NSE_FNO",
        instrument: str = "OPTIDX",
    ) -> tuple[ParseResult, dict[str, Any]]:
        """Expired/rolling options history via `expired_options_data` (POST /charts/rollingoption).

        `strike` is a label (ATM, ATM±N; docs: ±10 for index near expiry, ±3 otherwise);
        the real strike comes back per bar. Docs: expiryCode 1=near, 2=next, 3=far.
        """
        interval = validate_interval(interval)
        offset = parse_strike_label(strike)
        if abs(offset) > 10:
            raise ValueError("strike offset beyond ATM±10 is not offered by Dhan")
        option_type = option_type.upper()
        if option_type not in ("CALL", "PUT"):
            raise ValueError("option_type must be CALL or PUT")
        if expiry_flag not in ("WEEK", "MONTH"):
            raise ValueError("expiry_flag must be WEEK or MONTH")
        if int(expiry_code) not in (1, 2, 3):
            raise ValueError("expiry_code must be 1 (near), 2 (next) or 3 (far)")
        bad = [f for f in required_data if f not in ROLLING_FIELDS]
        if bad:
            raise ValueError(f"unknown required_data fields: {bad}")
        if to_date < from_date:
            raise ValueError("to_date must be on/after from_date")
        self.history_limiter.wait()
        resp = self.__client.expired_options_data(
            security_id=str(underlying.security_id),
            exchange_segment=exchange_segment,
            instrument_type=instrument,
            expiry_flag=expiry_flag,
            expiry_code=int(expiry_code),
            strike=strike.upper(),
            drv_option_type=option_type,
            required_data=list(required_data),
            from_date=from_date.isoformat(),
            to_date=to_date.isoformat(),
            interval=interval,
        )
        return parse_rolling_option(self._unwrap_payload(resp), label=strike.upper()), resp
