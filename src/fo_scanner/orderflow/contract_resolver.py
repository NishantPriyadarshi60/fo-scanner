"""Front-month NIFTY Futures contract resolver with automatic expiry rollover."""

from __future__ import annotations

import csv
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

from fo_scanner.config import ROOT
from fo_scanner.market_calendar import expiry_chain_tradable, now_ist
from fo_scanner.orderflow.models import FuturesContract

log = logging.getLogger(__name__)

DHAN_SCRIP_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
DEFAULT_SCRIP_CACHE = ROOT / "data" / "dhan_scrip_master.csv"
DEFAULT_NIFTY_LOT_SIZE = 65


def _parse_int(value: str | None, default: int) -> int:
    if not value:
        return default
    try:
        return int(float(value.strip()))
    except (TypeError, ValueError):
        return default


def _format_symbol(underlying: str, expiry: date, raw_symbol: str | None) -> str:
    cleaned = (raw_symbol or "").strip()
    if cleaned:
        return cleaned
    return f"{underlying}-{expiry.strftime('%b%Y')}-FUT"


def resolve_from_scrip_master_csv(
    csv_path: str | Path,
    *,
    underlying: str = "NIFTY",
    as_of: datetime | None = None,
    default_lot_size: int = DEFAULT_NIFTY_LOT_SIZE,
) -> FuturesContract:
    """Resolve the nearest tradable NSE FUTIDX contract from a Dhan scrip-master CSV.

    Automatically rolls over to the next monthly contract once the front expiry has
    passed (or after 15:30 IST on expiry day).
    """
    now = as_of or now_ist()
    target = underlying.strip().upper()
    candidates: list[FuturesContract] = []

    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            inst = (
                row.get("SEM_INSTRUMENT_NAME")
                or row.get("INSTRUMENT")
                or ""
            ).strip().upper()
            exch = (
                row.get("SEM_EXM_EXCH_ID")
                or row.get("EXCH_ID")
                or ""
            ).strip().upper()
            if inst != "FUTIDX" or exch != "NSE":
                continue

            sym = (
                row.get("UNDERLYING_SYMBOL")
                or row.get("SM_SYMBOL_NAME")
                or row.get("SEM_TRADING_SYMBOL")
                or ""
            ).strip().upper()
            if not (sym == target or sym.startswith(target + "-") or sym.startswith(target + " ")):
                continue

            raw_exp = (
                row.get("SEM_EXPIRY_DATE")
                or row.get("SM_EXPIRY_DATE")
                or ""
            ).strip()[:10]
            try:
                exp = date.fromisoformat(raw_exp)
            except ValueError:
                continue

            if not expiry_chain_tradable(exp, now):
                continue

            sid = (
                row.get("SEM_SMST_SECURITY_ID")
                or row.get("SECURITY_ID")
                or ""
            ).strip()
            if not sid:
                continue

            raw_trading_sym = (
                row.get("SEM_TRADING_SYMBOL")
                or row.get("DISPLAY_NAME")
                or row.get("SEM_CUSTOM_SYMBOL")
            )
            lot_size = _parse_int(
                row.get("SEM_LOT_UNITS") or row.get("LOT_SIZE"),
                default=default_lot_size,
            )
            candidates.append(
                FuturesContract(
                    security_id=sid,
                    symbol=_format_symbol(target, exp, raw_trading_sym),
                    underlying=target,
                    expiry=exp,
                    lot_size=lot_size,
                    exchange_segment="NSE_FNO",
                    exchange_code=2,
                )
            )

    if not candidates:
        raise LookupError(
            f"No active NSE FUTIDX contract found for {target} as of {now.date().isoformat()} in {csv_path}"
        )

    candidates.sort(key=lambda c: (c.expiry or date.max, c.security_id))
    return candidates[0]


def fetch_scrip_master_csv(
    cache_path: Path = DEFAULT_SCRIP_CACHE,
    *,
    url: str = DHAN_SCRIP_MASTER_URL,
    max_age_hours: float = 12.0,
    timeout_sec: float = 30.0,
) -> Path:
    """Download and cache Dhan's public scrip-master CSV if missing or stale."""
    if cache_path.exists():
        mtime = datetime.fromtimestamp(cache_path.stat().st_mtime)
        if datetime.now() - mtime < timedelta(hours=max_age_hours):
            return cache_path

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    log.info("Downloading Dhan scrip master CSV to %s", cache_path)
    with httpx.Client(timeout=timeout_sec, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        tmp = cache_path.with_suffix(".csv.tmp")
        tmp.write_bytes(resp.content)
        tmp.replace(cache_path)
    return cache_path


def resolve_front_month_nifty_futures(
    *,
    security_id_override: str | None = None,
    symbol_override: str | None = None,
    expiry_override: date | None = None,
    lot_size: int = DEFAULT_NIFTY_LOT_SIZE,
    scrip_master_csv: str | Path | None = None,
    allow_download: bool = False,
    as_of: datetime | None = None,
) -> FuturesContract:
    """Resolve the active front-month NIFTY Futures contract.

    Priority:
      1. Explicit security_id_override (e.g. --security-id 53001)
      2. Explicit scrip_master_csv path
      3. Cached data/dhan_scrip_master.csv (downloaded only when allow_download=True)
    """
    if security_id_override:
        sid = str(security_id_override).strip()
        sym = (symbol_override or "").strip() or f"NIFTY-FUT-{sid}"
        return FuturesContract(
            security_id=sid,
            symbol=sym,
            underlying="NIFTY",
            expiry=expiry_override,
            lot_size=lot_size,
            exchange_segment="NSE_FNO",
            exchange_code=2,
        )

    csv_path = Path(scrip_master_csv) if scrip_master_csv else DEFAULT_SCRIP_CACHE
    if not csv_path.exists():
        if allow_download:
            csv_path = fetch_scrip_master_csv(csv_path)
        else:
            raise FileNotFoundError(
                f"Scrip master CSV not found at {csv_path}. "
                "Pass --security-id, --scrip-master <path>, or --download-scrip-master."
            )

    return resolve_from_scrip_master_csv(
        csv_path,
        underlying="NIFTY",
        as_of=as_of,
        default_lot_size=lot_size,
    )
