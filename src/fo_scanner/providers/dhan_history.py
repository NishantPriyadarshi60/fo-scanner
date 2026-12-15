"""Typed parsers + normalized files for Dhan history endpoints (read-only data).

Verified against dhanhq 2.3.0 (`dhanhq/_historical_data.py`) and the DhanHQ v2 docs:

* ``intraday_minute_data(security_id, exchange_segment, instrument_type, from_date,
  to_date, interval=1, oi=False)`` → ``POST /v2/charts/intraday``. Body arrays
  ``open/high/low/close/volume/timestamp`` (+ ``open_interest`` when ``oi`` is true);
  ``timestamp`` = epoch seconds. Docs: up to 90 days per call, last 5 years, active
  instruments only (expired futures contracts are not available here).
* ``expired_options_data(security_id, exchange_segment, instrument_type, expiry_flag,
  expiry_code, strike, drv_option_type, required_data, from_date, to_date, interval=1)``
  → ``POST /v2/charts/rollingoption``. Body ``{"data": {"ce": {...arrays...},
  "pe": null}}``; arrays ``open/high/low/close/volume/iv/oi/spot/strike/timestamp``.
  Docs (Dec 2026) say "up to one day of data in a single API call"; older notes said
  30 days — the probe measures it. Strike is a *label* (ATM, ATM±N); the real strike
  is per bar in ``strike``.

The SDK wraps the body as ``{"status": "success", "remarks": "", "data": <body>}``.
Everything here is pure (no network).
"""

from __future__ import annotations

import gzip
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from fo_scanner.market_calendar import IST, as_ist

INTERVALS = (1, 5, 15, 25, 60)
ROLLING_FIELDS = ("open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot")
INTRADAY_MAX_DAYS = 90
STRIKE_LABEL_RE = re.compile(r"^ATM(?:([+-])(\d{1,2}))?$")

FUTURES_FORMAT = "fo_scanner.futures_1m.v1"
ROLLING_FORMAT = "fo_scanner.rolling_options.v1"


class HistoryParseError(ValueError):
    """Payload did not have the documented shape."""


# --------------------------------------------------------------------------- utils
def _num(x: Any) -> float | None:
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def epoch_to_ist(value: Any) -> datetime:
    v = float(value)
    if v > 1e12:  # milliseconds
        v /= 1000.0
    return datetime.fromtimestamp(v, tz=timezone.utc).astimezone(IST)


def _body(payload: Any) -> Any:
    """Strip the SDK envelope ({status, remarks, data}) and an inner {"data": ...}."""
    node = payload
    for _ in range(3):
        if isinstance(node, dict) and "status" in node and "data" in node and "open" not in node:
            node = node["data"]
            continue
        break
    return node


def parse_strike_label(label: str) -> int:
    """'ATM' → 0, 'ATM+3' → 3, 'ATM-10' → -10. Raises ValueError otherwise."""
    m = STRIKE_LABEL_RE.match((label or "").strip().upper())
    if not m:
        raise ValueError(f"strike label must look like ATM, ATM+N or ATM-N; got {label!r}")
    if not m.group(1):
        return 0
    n = int(m.group(2))
    return n if m.group(1) == "+" else -n


def strike_label(offset: int) -> str:
    return "ATM" if offset == 0 else f"ATM{offset:+d}"


# ----------------------------------------------------------------- futures (1-min)
@dataclass(frozen=True)
class MinuteBar:
    ts: datetime
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None
    oi: float | None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = as_ist(self.ts).isoformat()
        return d

    @staticmethod
    def from_dict(d: dict) -> "MinuteBar":
        return MinuteBar(
            ts=as_ist(datetime.fromisoformat(d["ts"])),
            open=_num(d.get("open")),
            high=_num(d.get("high")),
            low=_num(d.get("low")),
            close=_num(d.get("close")),
            volume=_num(d.get("volume")),
            oi=_num(d.get("oi")),
        )


@dataclass(frozen=True)
class ParseResult:
    bars: list
    warnings: list[str]
    fields_present: tuple[str, ...]


def parse_intraday_bars(payload: Any) -> ParseResult:
    body = _body(payload)
    if not isinstance(body, dict):
        raise HistoryParseError(f"intraday payload must be an object, got {type(body).__name__}")
    ts = body.get("timestamp")
    if ts is None:
        if not any(body.get(k) for k in ("open", "close")):
            return ParseResult([], ["empty payload (no timestamp array)"], ())
        raise HistoryParseError("intraday payload has prices but no timestamp array")
    if not isinstance(ts, list):
        raise HistoryParseError("timestamp must be a list")
    keys = {"open": "open", "high": "high", "low": "low", "close": "close", "volume": "volume", "oi": "open_interest"}
    arrays: dict[str, list | None] = {}
    warnings: list[str] = []
    present = []
    for out_key, in_key in keys.items():
        arr = body.get(in_key)
        if out_key == "oi" and arr is None:
            arr = body.get("oi")
        if arr is None:
            arrays[out_key] = None
            continue
        if not isinstance(arr, list):
            raise HistoryParseError(f"{in_key} must be a list")
        if len(arr) != len(ts):
            warnings.append(f"{in_key} has {len(arr)} values for {len(ts)} timestamps; extra/missing treated as null")
        arrays[out_key] = arr
        present.append(out_key)
    bars = []
    for i, t in enumerate(ts):
        def g(k):
            arr = arrays[k]
            return _num(arr[i]) if arr is not None and i < len(arr) else None

        bars.append(MinuteBar(epoch_to_ist(t), g("open"), g("high"), g("low"), g("close"), g("volume"), g("oi")))
    return ParseResult(bars, warnings, tuple(present))


# ---------------------------------------------------------- rolling (expired) options
@dataclass(frozen=True)
class RollingOptionBar:
    ts: datetime
    label: str  # ATM / ATM±N as requested
    option_type: str  # CE | PE
    strike: float | None  # actual per-bar strike (rebuild contracts from this)
    spot: float | None
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None
    oi: float | None
    iv: float | None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = as_ist(self.ts).isoformat()
        return d

    @staticmethod
    def from_dict(d: dict) -> "RollingOptionBar":
        return RollingOptionBar(
            ts=as_ist(datetime.fromisoformat(d["ts"])),
            label=str(d.get("label") or "ATM"),
            option_type=str(d["option_type"]),
            strike=_num(d.get("strike")),
            spot=_num(d.get("spot")),
            open=_num(d.get("open")),
            high=_num(d.get("high")),
            low=_num(d.get("low")),
            close=_num(d.get("close")),
            volume=_num(d.get("volume")),
            oi=_num(d.get("oi")),
            iv=_num(d.get("iv")),
        )


def parse_rolling_option(payload: Any, *, label: str = "ATM") -> ParseResult:
    """Parse one rollingoption response (CE and/or PE side)."""
    parse_strike_label(label)
    body = _body(payload)
    if isinstance(body, dict) and "data" in body and isinstance(body["data"], (dict, type(None))):
        body = body["data"]
    if body is None:
        return ParseResult([], ["empty payload"], ())
    if not isinstance(body, dict):
        raise HistoryParseError(f"rollingoption payload must be an object, got {type(body).__name__}")
    bars: list[RollingOptionBar] = []
    warnings: list[str] = []
    present: set[str] = set()
    for side_key, opt in (("ce", "CE"), ("pe", "PE")):
        side = body.get(side_key)
        if side is None:
            continue
        if not isinstance(side, dict):
            raise HistoryParseError(f"{side_key} must be an object or null")
        ts = side.get("timestamp") or []
        if not isinstance(ts, list):
            raise HistoryParseError(f"{side_key}.timestamp must be a list")
        arrays = {}
        for f in ROLLING_FIELDS:
            arr = side.get(f)
            if arr is None:
                arrays[f] = None
                continue
            if not isinstance(arr, list):
                raise HistoryParseError(f"{side_key}.{f} must be a list")
            if len(arr) != len(ts):
                warnings.append(f"{side_key}.{f} has {len(arr)} values for {len(ts)} timestamps")
            arrays[f] = arr
            present.add(f)
        for i, t in enumerate(ts):
            def g(k):
                arr = arrays[k]
                return _num(arr[i]) if arr is not None and i < len(arr) else None

            bars.append(
                RollingOptionBar(
                    ts=epoch_to_ist(t), label=label.upper(), option_type=opt, strike=g("strike"),
                    spot=g("spot"), open=g("open"), high=g("high"), low=g("low"), close=g("close"),
                    volume=g("volume"), oi=g("oi"), iv=g("iv"),
                )
            )
    return ParseResult(bars, warnings, tuple(sorted(present)))


# --------------------------------------------------------------- normalized files
def _open_write(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".gz":
        return gzip.open(path, "wt", encoding="utf-8")
    return path.open("w", encoding="utf-8")


def _open_read(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open("r", encoding="utf-8")


def save_futures_bars(path: str | Path, bars: Sequence[MinuteBar], meta: dict | None = None) -> Path:
    p = Path(path)
    doc = {"format": FUTURES_FORMAT, "meta": meta or {}, "bars": [b.to_dict() for b in bars]}
    with _open_write(p) as fh:
        json.dump(doc, fh, separators=(",", ":"))
    return p


def load_futures_bars(path: str | Path) -> tuple[list[MinuteBar], dict]:
    with _open_read(Path(path)) as fh:
        doc = json.load(fh)
    if doc.get("format") != FUTURES_FORMAT:
        raise HistoryParseError(f"not a {FUTURES_FORMAT} file")
    return [MinuteBar.from_dict(d) for d in doc.get("bars", [])], doc.get("meta", {})


def save_rolling_dataset(
    path: str | Path,
    option_bars: Sequence[RollingOptionBar],
    meta: dict | None = None,
    futures_bars: Sequence[MinuteBar] | None = None,
) -> Path:
    """Normalized Stage A input. Explicitly tagged: close prices, no bid/ask."""
    p = Path(path)
    doc = {
        "format": ROLLING_FORMAT,
        "stage": "A-dev",
        "price_source": "close",
        "has_bid_ask": False,
        "meta": meta or {},
        "option_bars": [b.to_dict() for b in option_bars],
        "futures_bars": [b.to_dict() for b in (futures_bars or [])],
    }
    with _open_write(p) as fh:
        json.dump(doc, fh, separators=(",", ":"))
    return p


def load_rolling_dataset(path: str | Path) -> tuple[list[RollingOptionBar], list[MinuteBar], dict]:
    with _open_read(Path(path)) as fh:
        doc = json.load(fh)
    if doc.get("format") != ROLLING_FORMAT:
        raise HistoryParseError(f"not a {ROLLING_FORMAT} file")
    meta = dict(doc.get("meta", {}))
    meta.setdefault("stage", doc.get("stage"))
    meta.setdefault("price_source", doc.get("price_source"))
    meta.setdefault("has_bid_ask", doc.get("has_bid_ask"))
    return (
        [RollingOptionBar.from_dict(d) for d in doc.get("option_bars", [])],
        [MinuteBar.from_dict(d) for d in doc.get("futures_bars", [])],
        meta,
    )


def date_span_days(from_date: date, to_date: date) -> int:
    return (to_date - from_date).days


def validate_interval(interval: int) -> int:
    if int(interval) not in INTERVALS:
        raise ValueError(f"interval must be one of {INTERVALS}")
    return int(interval)


def dedupe_sorted(bars: Iterable, key=lambda b: b.ts) -> list:
    out, seen = [], set()
    for b in sorted(bars, key=key):
        k = (key(b), getattr(b, "option_type", None), getattr(b, "label", None))
        if k in seen:
            continue
        seen.add(k)
        out.append(b)
    return out
