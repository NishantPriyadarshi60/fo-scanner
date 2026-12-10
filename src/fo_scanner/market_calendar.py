"""NSE F&O session helpers (IST).

Post 7 Dec 2026: F&O session runs to 15:45; expiring index contracts stop at 15:30
and settle on 15:00–15:30 constituent VWAP (verify against NSE circulars).
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 45)
# Cash / index spot continuous session ends ~15:30; non-expiring F&O to 15:45 (post–7 Dec 2026).
CASH_SESSION_CLOSE = time(15, 30)
EXPIRY_CHAIN_CUTOFF = time(15, 30)
SETTLEMENT_WINDOW_START = time(15, 0)


def now_ist() -> datetime:
    return datetime.now(IST)


def is_weekday(now: datetime | None = None) -> bool:
    now = now or now_ist()
    return now.weekday() < 5


def market_session_open(now: datetime | None = None) -> bool:
    """True during regular F&O hours Mon–Fri 09:15–15:45 IST."""
    now = now or now_ist()
    if not is_weekday(now):
        return False
    t = now.time()
    return SESSION_OPEN <= t <= SESSION_CLOSE


def expiry_chain_tradable(expiry: date, now: datetime | None = None) -> bool:
    """Skip expiring index chain after 15:30 IST on its expiry day."""
    now = now or now_ist()
    if expiry != now.date():
        return True
    return now.time() <= EXPIRY_CHAIN_CUTOFF


def in_expiry_settlement_window(expiry: date, now: datetime | None = None) -> bool:
    """Flag 15:00–15:30 on expiry day as a separate regime for research samples."""
    now = now or now_ist()
    if expiry != now.date() or not is_weekday(now):
        return False
    t = now.time()
    return SETTLEMENT_WINDOW_START <= t <= EXPIRY_CHAIN_CUTOFF


def spot_may_be_stale(now: datetime | None = None) -> bool:
    """True in 15:30–15:45 IST weekdays when options may still trade but spot is not continuous.

    Prefer synthetic forward for ATM / moneyness / residual spot-effect in this window.
    """
    now = now or now_ist()
    if not is_weekday(now):
        return False
    t = now.time()
    return CASH_SESSION_CLOSE < t <= SESSION_CLOSE
